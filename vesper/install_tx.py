"""Local atomic install and uninstall transactions for Vesper.

Handles file-level staging, journaled apply, lock coordination with the SQLite index,
and three-way JSON merge on uninstall without any remote update or legacy migration code.
"""
from contextlib import contextmanager
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import sys
import tempfile
import time

MANAGED_SKILL_PATHS = frozenset(
    root + '/skills/' + name + '/' + filename
    for root in ('.agents', '.claude')
    for name in ('vesper', 'vesper-doctor', 'vesper-audit', 'vesper-import')
    for filename in (('SKILL.md', 'reference.md') if name == 'vesper' else ('SKILL.md',))
)
SKILL_FILE = re.compile(r'(?:\.agents|\.claude)/skills/[^/]+/(?:SKILL|reference)\.md')
INSTALL_TEMP = re.compile(r'\.vesper-install-[a-z0-9_]{8}')


def transaction_hook(phase, index=None):
    return None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def version(value):
    match = re.fullmatch(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)', value)
    if not match:
        raise ValueError('invalid semantic version: ' + str(value))
    return tuple(int(part) for part in match.groups())


def _read_only(path):
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _safe_replace(source, destination):
    attempts = 5 if os.name == 'nt' else 1
    for attempt in range(attempts):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if (attempt == attempts - 1 or getattr(exc, 'winerror', None) not in (5, 32, 33)
                    or _read_only(destination)):
                raise
            time.sleep(0.015 * (2 ** attempt))


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.vesper-install-')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _safe_replace(temporary, path)
        try:
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def encode(data):
    return base64.b64encode(data).decode() if data is not None else None


def decode(data):
    return base64.b64decode(data) if data is not None else None


def jbytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()


def unchanged(actual, *expected):
    return any(
        actual == value or (
            actual is not None and value is not None
            and actual.replace(b'\r\n', b'\n') == value.replace(b'\r\n', b'\n')
        )
        for value in expected
    )


def roots(vault, state):
    vault, state = Path(vault).resolve(), Path(state).resolve()
    if not vault.is_dir() or state.is_relative_to(vault):
        raise ValueError('existing vault and dedicated external state required')
    return vault, state


def current_version(vault):
    path = Path(vault) / '.vesper-version'
    value = path.read_text(encoding='utf-8').strip() if path.exists() else '0.0.0'
    version(value)
    return value


@contextmanager
def locked(vault, state):
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    connections = []
    try:
        for path in (state / 'install-lock.sqlite3', state / 'memory.sqlite3'):
            if path.name == 'memory.sqlite3':
                if not path.is_file():
                    continue
                connection = sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=5)
            else:
                connection = sqlite3.connect(path, timeout=30)
            connections.append(connection)
            connection.execute('BEGIN IMMEDIATE')
        yield
    except sqlite3.OperationalError as exc:
        raise ValueError('runtime/installer busy; retry after active work finishes') from exc
    finally:
        for connection in reversed(connections):
            connection.close()


def _is_link(path):
    info = os.lstat(path)
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    )


def _contained(root, path):
    if path.resolve().is_relative_to(root.resolve()):
        return True
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    current = root
    for part in relative.parts:
        current = current / part
        try:
            if _is_link(current):
                return False
        except FileNotFoundError:
            return True
        except OSError:
            return False
    return True


def _destination(vault, state, operation):
    root = vault if operation['scope'] == 'vault' else state
    name = operation['name']
    if name == '.vesper-version' and 'stamp_target' in operation:
        name = operation['stamp_target']
        if (root / '.vesper-version').resolve() != root / name:
            raise ValueError('install conflict: version stamp target changed')
    if Path(name).is_absolute() or '..' in Path(name).parts:
        raise ValueError('unsafe transaction path')
    path = root / name
    if not _contained(root, path):
        raise ValueError('transaction target escapes root')
    return path


def _prune_emptied_skill_folders(vault, state, journal):
    for operation in journal['operations']:
        if operation.get('scope') != 'vault' or operation.get('new') is not None:
            continue
        if not SKILL_FILE.fullmatch(operation['name']):
            continue
        folder = _destination(vault, state, operation).parent
        try:
            if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass


def _runtime_health(state):
    path = Path(state) / 'memory.sqlite3'
    if not path.exists():
        return
    connection = sqlite3.connect(path)
    try:
        row = connection.execute('PRAGMA quick_check').fetchone()
        if not row or row[0] != 'ok':
            raise ValueError('state index health check failed')
    finally:
        connection.close()


def _unlink_skill_mirrors(vault, journal):
    managed = {op['name'] for op in journal['operations'] if op['scope'] == 'vault'}
    for name in journal.get('skill_mirrors', []):
        parts = PurePosixPath(name).parts
        if (len(parts) not in (3, 4) or parts[0] != '.claude'
                or parts[1] != 'skills' or (len(parts) == 4 and parts[3] not in ('SKILL.md', 'reference.md'))):
            raise ValueError('invalid uninstall skill mirror')
        expected = PurePosixPath('.agents', 'skills', parts[2])
        canonical = (expected / (parts[3] if len(parts) == 4 else 'SKILL.md')).as_posix()
        if canonical not in managed or canonical not in MANAGED_SKILL_PATHS:
            raise ValueError('unrecognized uninstall skill mirror')
        link = vault.joinpath(*parts)
        if link.parent.resolve() != link.parent:
            raise ValueError('uninstall skill mirror parent changed: ' + name)
        try:
            info = link.lstat()
        except FileNotFoundError:
            continue
        target = vault / (canonical if len(parts) == 4 else expected)
        if target.resolve() != target or link.resolve() != target:
            raise ValueError('uninstall skill mirror target changed: ' + name)
        if stat.S_ISLNK(info.st_mode):
            link.unlink()
        elif os.name == 'nt' and getattr(info, 'st_reparse_tag', None) == stat.IO_REPARSE_TAG_MOUNT_POINT:
            link.rmdir()
        else:
            raise ValueError('uninstall skill mirror is no longer a link: ' + name)


def _sweep_update_temps(vault, state, journal):
    folders = set()
    for operation in journal.get('operations', []):
        if not isinstance(operation, dict) or operation.get('scope') != 'vault':
            continue
        try:
            folders.add(_destination(vault, state, operation).parent)
        except (ValueError, OSError, KeyError, TypeError):
            continue
    for folder in folders:
        try:
            if _is_link(folder):
                continue
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            if not INSTALL_TEMP.fullmatch(entry.name):
                continue
            try:
                if entry.is_file(follow_symlinks=False) and not _is_link(entry.path):
                    os.unlink(entry.path)
            except OSError:
                pass


def _planned_mode(new_mode, old_mode):
    if new_mode is None or old_mode is None:
        return new_mode
    return (new_mode & ~0o077) | (new_mode & old_mode & 0o077)


def previous_release(vault, state, installed, target):
    path = Path(state) / 'last-install.json'
    if installed != target or not path.exists():
        return None
    record = json.loads(path.read_bytes())
    if (record.get('direction') == 'update' and record.get('vault') == str(vault)
            and record.get('to_version') == target and record.get('from_version') not in (None, '0.0.0', target)):
        return record
    return None


def _reinstall_backup(record, journal):
    changes = {(op['scope'], op['name']): op for op in journal['operations']}
    for item in record['operations']:
        change = changes.pop((item['scope'], item['name']), None)
        if change and unchanged(decode(change['old']), decode(item['new'])):
            item['new'] = change['new']
            if 'new_mode' in change:
                item['new_mode'] = change['new_mode']
    record['operations'][-1:-1] = changes.values()
    return record


def _apply(vault, state, journal):
    finalized_bytes = None
    previous = None
    if journal['direction'] == 'update':
        previous = previous_release(vault, state, journal['from_version'], journal['to_version'])
    _sweep_update_temps(vault, state, journal)
    if journal['direction'] == 'uninstall':
        _unlink_skill_mirrors(vault, journal)
    for index, operation in enumerate(journal['operations']):
        path = _destination(vault, state, operation)
        if operation['name'] == '.vesper-version':
            if journal['direction'] != 'uninstall':
                _runtime_health(state)
            for prior in journal['operations'][:index]:
                target = _destination(vault, state, prior)
                actual_prior = target.read_bytes() if target.exists() else None
                if actual_prior != decode(prior['new']):
                    raise ValueError('managed file changed before version verification')
        before, after = decode(operation['old']), decode(operation['new'])
        new_mode = operation.get('new_mode')
        if journal['direction'] == 'update':
            new_mode = _planned_mode(new_mode, operation.get('old_mode'))
        actual = path.read_bytes() if path.exists() else None
        if actual != after:
            if actual != before:
                raise ValueError('install conflict: managed target changed ' + operation['name'])
            read_only = path.exists() and not os.access(path, os.W_OK)
            if read_only:
                try:
                    path.chmod(stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
            if after is None:
                path.unlink(missing_ok=True)
            else:
                atomic(path, after)
                if new_mode is not None:
                    path.chmod(new_mode)
                if read_only:
                    path.chmod(stat.S_IMODE(path.stat().st_mode) & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        if path.exists() and new_mode is not None and os.access(path, os.W_OK):
            path.chmod(new_mode)
        if path.exists() and operation.get('new_mtime') is not None:
            os.utime(path, (operation['new_mtime'], operation['new_mtime']))
        transaction_hook('after_replace', index)
    _prune_emptied_skill_folders(vault, state, journal)
    if journal['direction'] == 'update':
        if previous is not None:
            finalized_bytes = jbytes(_reinstall_backup(previous, journal))
        atomic(state / 'last-install.json', finalized_bytes if finalized_bytes is not None else jbytes(journal))
    elif journal.get('source') != 'pending':
        (state / 'last-install.json').unlink(missing_ok=True)
    (state / 'install-journal.json').unlink(missing_ok=True)


def _recover_locked(vault, state):
    path = state / 'install-journal.json'
    if not path.exists():
        return {'status': 'noop', 'version': current_version(vault)}
    journal = json.loads(path.read_text(encoding='utf-8'))
    if journal.get('vault') != str(vault):
        raise ValueError('journal belongs to another vault')
    _apply(vault, state, journal)
    return {'status': 'recovered', 'version': current_version(vault)}


def recover(vault, state):
    vault, state = roots(vault, state)
    with locked(vault, state):
        return _recover_locked(vault, state)


def _merge_json(base, current, target):
    absent = object()

    def merge(b, c, t):
        if c == b:
            return t
        if t == b:
            return c
        if c == t:
            return c
        if all(isinstance(v, dict) for v in (b, c, t)):
            result = {}
            for key in b.keys() | c.keys() | t.keys():
                value = merge(b.get(key, absent), c.get(key, absent), t.get(key, absent))
                if value is not absent:
                    result[key] = value
            return result
        raise ValueError('overlapping configuration edit')

    return jbytes(merge(json.loads(base), json.loads(current), json.loads(target)))
