"""Low-level note filesystem validation, UTF-8 checks, and cooperative locking.

Depends only on util, source_paths, and core_text (Layer 2).
"""
from contextlib import contextmanager
import errno
import hashlib
import math
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import sys
import threading
import time
import unicodedata

LOCAL_DIRECTORY = '.vesper-note-write'


_HELD_LOCKS = threading.local()


class NoteConflict(Exception):
    pass


class Utf8InputError(UnicodeError):
    """Text that is not standard UTF-8; raised before any source write (#543).

    Lone surrogates and CESU-8 encoded supplementary characters are rejected, never
    passed through or replaced. A UnicodeError, so also a ValueError for callers.
    """


_SURROGATE = re.compile('[\ud800-\udfff]')


def _encoded_surrogate(raw, at, first, last):
    """The surrogate a 3-byte ED sequence encodes, as CESU-8/WTF-8 do; 0 otherwise."""
    if (len(raw) >= at + 3 and raw[at] == 0xED and first <= raw[at + 1] <= last
            and 0x80 <= raw[at + 2] <= 0xBF):
        return 0xD000 | ((raw[at + 1] & 0x3F) << 6) | (raw[at + 2] & 0x3F)
    return 0


def _pair(high, low):
    return 0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00)


def _byte_problem(raw, start, where):
    high = _encoded_surrogate(raw, start, 0xA0, 0xAF)
    low = _encoded_surrogate(raw, start + 3, 0xB0, 0xBF) if high else 0
    if low:
        return 'CESU-8 encoded U+%X (surrogate pair U+%04X U+%04X) at %s' % (
            _pair(high, low), high, low, where)
    single = _encoded_surrogate(raw, start, 0xA0, 0xBF)
    if single:
        return 'encoded lone surrogate U+%04X at %s' % (single, where)
    return 'invalid UTF-8 sequence starting with byte 0x%02X at %s' % (raw[start], where)


def utf8_problem(raw, start):
    """Describe the invalid UTF-8 at raw[start], e.g. from UnicodeDecodeError.start."""
    return _byte_problem(raw, start, 'byte %d' % start)


def decode_utf8(raw, what='source'):
    """Strict UTF-8 decode whose error names CESU-8 and lone surrogates."""
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise Utf8InputError(what + ' is not valid UTF-8: ' + utf8_problem(raw, exc.start) +
                             '; it was left unchanged, re-save it as standard UTF-8 '
                             '(lone surrogates and CESU-8 are rejected)') from exc


def require_utf8_text(value, what, *, allow_nul=False):
    """Reject surrogates and (by default) NUL bytes; other types are left to the caller.

    A str only keeps surrogates that could not form a character: JSON decodes a valid
    \\ud83d\\ude00 escape pair to one character. Adjacent high/low code points came from
    CESU-8 or UTF-16 units decoded one by one; POSIX argv and streams carry
    undecodable bytes as U+DC80..U+DCFF (surrogateescape).
    """
    if not isinstance(value, str):
        return value
    match = _SURROGATE.search(value)
    if match is None:
        if not allow_nul:
            nul = value.find('\x00')
            if nul != -1:
                raise ValueError(what + ' cannot contain NUL byte (U+0000 at character %d); '
                                 'nothing was written' % nul)
        return value
    at = match.start()
    where = 'character %d' % at
    first = ord(value[at])
    second = ord(value[at + 1]) if at + 1 < len(value) else 0
    if 0xD800 <= first <= 0xDBFF and 0xDC00 <= second <= 0xDFFF:
        problem = 'CESU-8/UTF-16 surrogate pair U+%04X U+%04X instead of U+%X at %s' % (
            first, second, _pair(first, second), where)
    else:
        problem = 'unpaired surrogate U+%04X at %s' % (first, where)
        if 0xDC80 <= first <= 0xDCFF:
            end = at
            while end < len(value) and 0xDC80 <= ord(value[end]) <= 0xDCFF:
                end += 1
            escaped = bytes(ord(char) - 0xDC00 for char in value[at:end])
            if _encoded_surrogate(escaped, 0, 0xA0, 0xBF):
                problem = _byte_problem(escaped, 0, where) + ' (undecodable input bytes)'
            else:
                problem += ' (undecodable input byte 0x%02X)' % escaped[0]
    raise Utf8InputError(what + ' is not valid UTF-8: ' + problem +
                         '; nothing was written, send standard UTF-8 '
                         '(lone surrogates and CESU-8 are rejected)')


def require_utf8_values(value, what):
    """require_utf8_text over JSON-like nested dict keys, values and list items."""
    if isinstance(value, dict):
        for key, item in value.items():
            require_utf8_text(key, what + ' key')
            require_utf8_values(item, what + '.' + key if isinstance(key, str) else what)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            require_utf8_values(item, '%s[%d]' % (what, index))
    else:
        require_utf8_text(value, what)
    return value


def _unlinked(path):
    """Also reject junctions on Python 3.11, which has no Path.is_junction()."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
        raise ValueError('symlink or junction path rejected')


MAX_NAME_BYTES = 255


MAX_SOURCE_BYTES = 512


_RESERVED_CHARACTERS = '<>:"|?*'


def validate_source_name(source):
    """Reject nonportable names before note-create, task-create or a creating note-edit writes.

    Reading or editing a file that already exists does not use this. An existing note
    whose name is legal on macOS or Linux, such as knowledge/Neden?.md, stays readable.
    """
    _source_name(source, creating=True)


def _source_name(source, *, creating):
    """creating adds the portability checks. Read and edit keep main's set."""
    if not isinstance(source, str) or not source or '\\' in source or (':' in source and not creating):
        raise ValueError('use a vault-relative Markdown path with / separators')
    # A surrogate would reach the filesystem as a CESU-8/raw-byte or UTF-16 name.
    require_utf8_text(source, 'source')
    parts = source.split('/')
    if creating:
        _portable_name(source, parts)
    if any(not part or part in ('.', '..') or part.startswith('.') or
           part.endswith((' ', '.')) for part in parts):
        raise ValueError('only visible vault-relative sources are supported')
    if not creating and any(re.fullmatch(r'(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', part)
                            for part in parts):
        raise ValueError('device paths are not sources')


def _portable_name(source, parts):
    try:
        size = len(source.encode('utf-8'))
    except UnicodeEncodeError:
        raise ValueError('source name is not valid Unicode text') from None
    for part in parts:
        if not part or part in ('.', '..'):
            continue  # reported by the shared visible-path check
        reserved = sorted({character for character in part
                           if ord(character) < 32 or ord(character) == 127 or character in _RESERVED_CHARACTERS})
        if reserved:
            raise ValueError('source name %r has characters Windows cannot store (%s); choose another name'
                             % (part, ' '.join(repr(character)[1:-1] for character in reserved)))
        if part.endswith((' ', '.')):
            raise ValueError('source name %r ends with a dot or space, which Windows drops; choose another name'
                             % part)
        if _windows_device(part):
            raise ValueError('source name %r is a reserved Windows device name (CON, PRN, AUX, NUL, COM0-9, '
                             'LPT0-9); device paths are not sources' % part)
        if len(part.encode('utf-8')) > MAX_NAME_BYTES:
            raise ValueError('source name is %d UTF-8 bytes; each folder or file name may be at most %d'
                             % (len(part.encode('utf-8')), MAX_NAME_BYTES))
    if size > MAX_SOURCE_BYTES:
        raise ValueError('source path is %d UTF-8 bytes; a new source may be at most %d' % (size, MAX_SOURCE_BYTES))


def _windows_device(part):
    # Windows trims trailing dots/spaces before the extension and treats these names, including
    # CONIN$/CONOUT$ and superscript digits (COM¹), as device paths whatever the extension.
    stem, dot, rest = part.partition('.')
    candidate = stem.rstrip(' .') + (dot + rest if dot else '')
    return re.fullmatch(
        r'(?i)(?:con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3\u2070\u2074-\u2079]|'
        r'lpt[0-9\u00b9\u00b2\u00b3\u2070\u2074-\u2079])(?:\..*)?',
        candidate) is not None


def _checked_source(engine, source):
    from vesper.source_paths import EXCLUDED_DIRS, EXCLUDED_FILES
    _source_name(source, creating=False)
    parts = source.split('/')
    folded = [part.casefold() for part in parts]
    if Path(source).suffix.lower() != '.md':
        raise ValueError('only Markdown sources are supported')
    if (folded[0] in ('tasks', 'receipts') or
            folded[:2] in (['daily', 'v3'], ['knowledge', 'v3'])):
        raise ValueError('managed source; use the dedicated Vesper command')
    if (folded[-1] in EXCLUDED_FILES or folded[-1].startswith('setup-') or
            any(part in EXCLUDED_DIRS for part in folded[:-1])):
        raise ValueError('configuration or excluded source rejected')
    from vesper.core_text import sensitive_source
    if sensitive_source(source):
        raise ValueError('source is under a sensitive directory excluded from the memory index')
    path = engine._path(source)
    # Sync follows a junction that stays inside the vault; a cooperative writer is stricter
    # and never writes through any link or reparse point between the vault and the note.
    cursor = path
    while cursor != engine.root and cursor != cursor.parent:
        _unlinked(cursor)
        cursor = cursor.parent
    return path


def source_path(engine, source):
    """Use the directory entry spelling, including case and Windows short aliases.

    A casefolded SQL lookup would conflate distinct files on a case-sensitive
    volume. Match actual filesystem identity, preferring an exact entry name,
    and recheck the stored path so an 8.3 alias cannot bypass source exclusions.
    """
    path = _checked_source(engine, source)
    cursor = engine.root
    info = None
    for part in path.relative_to(engine.root).parts:
        candidate = cursor / part
        _unlinked(candidate)
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            info = None
            cursor = candidate
            continue
        with os.scandir(cursor) as entries:
            children = list(entries)
        exact = next((entry for entry in children if entry.name == part), None)
        if exact is not None:
            cursor = cursor / exact.name
            continue
        # DirEntry.stat reports zero st_ino/st_dev on Windows; use lstat for
        # both identities instead of its cached FindFirstFile attributes.
        matches = [entry.name for entry in children
                   if os.path.samestat(info, (cursor / entry.name).lstat())]
        if len(matches) != 1:
            raise ValueError('ambiguous source alias; use the stored path spelling')
        cursor = cursor / matches[0]
    # A note is a regular file: never read, stage or replace a pipe, socket, device or folder.
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise ValueError('source is not a regular file')
    return _checked_source(engine, cursor.relative_to(engine.root).as_posix())


def _fsync_parent(path):
    # Windows does not expose directory fsync through this API. On POSIX, a
    # failed fsync must report a committed but unverified write, not success.
    if os.name != 'nt':
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


@contextmanager
def locked(engine, timeout=15):
    """Engine entry point; all human-note writers share the vault protocol."""
    with vault_locked(engine.root, timeout=timeout) as folder:
        yield folder


@contextmanager
def vault_locked(vault, timeout=15, *, shared=False):
    """Persistent vault-wide OS lock, also usable without a database/SyncEngine.

    Order: note lock -> optional companion lock -> database transaction.
    Recovery already holding the DB may only try this lock with timeout=0.
    shared is for a reader that may not write here: it waits for a running writer through a
    read-only handle and creates nothing, so a missing or unreadable lock file is an OSError.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ValueError('timeout must be a number')
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError('timeout must be finite and non-negative')
    vault = Path(vault).resolve()
    # Recovery can run inside note-create/note-edit's sync. Reuse only this
    # thread's lock; a forked child and other threads still need their own OS lock.
    held = getattr(_HELD_LOCKS, 'held', None)
    if held is None:
        held = _HELD_LOCKS.held = {}
    key = (os.getpid(), os.path.normcase(str(vault)))
    if key in held:
        yield held[key]
        return
    folder = vault / LOCAL_DIRECTORY
    _unlinked(folder)
    if not shared:
        folder.mkdir(exist_ok=True, mode=0o700)
        # Also protects existing installs whose top-level .gitignore is user-owned.
        ignore = folder / '.gitignore'
        _unlinked(ignore)
        try:
            with ignore.open('x', encoding='utf-8') as out:
                out.write('*\n')
        except FileExistsError:
            pass
    lock = folder / 'writer.lock'
    _unlinked(lock)
    deadline = time.monotonic() + timeout
    while True:
        _unlinked(lock)
        with lock.open('rb' if shared else 'a+b') as handle:
            # Windows can lock byte zero beyond EOF. Do not write a sentinel before
            # acquisition: another handle may already own that byte of an empty file.
            while True:
                try:
                    handle.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        # NFS grants an exclusive lock only to a handle opened for writing.
                        fcntl.flock(handle.fileno(), (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if time.monotonic() >= deadline:
                        raise NoteConflict('writer busy; reread the source and retry') from exc
                    time.sleep(0.05)

            stale = False
            try:
                st1 = os.fstat(handle.fileno())
                _unlinked(lock)
                st2 = os.stat(lock)
                if st1.st_dev != st2.st_dev or st1.st_ino != st2.st_ino:
                    stale = True
            except OSError:
                stale = True

            if stale:
                handle.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                if time.monotonic() >= deadline:
                    raise NoteConflict('writer busy; reread the source and retry')
                time.sleep(0.05)
                continue

            try:
                if not shared:  # a shared hold never stands in for the writer's lock
                    held[key] = folder
                try:
                    yield folder
                    return
                finally:
                    held.pop(key, None)
            finally:
                handle.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

