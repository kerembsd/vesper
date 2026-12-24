"""Read-only Kapi project link registry and filesystem identity helpers (Layer 4)."""
import ctypes
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import unicodedata

REGISTRY = 'kapi.json'


RECORD = 'kapi-kur.json'


SCHEMA = 1


NAME_LIMIT = 80


_ID = re.compile(r'prj_[0-9a-f]{24}')


SUMMARY_CHARS = 700


HARNESSES = ('claude', 'codex', 'antigravity')


class KapiError(ValueError):
    """A refusal or failure the person can act on; the message is Turkish and names no secret."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _real(path):
    """Canonical absolute spelling. On Windows realpath expands 8.3 short names and restores case."""
    return os.path.realpath(os.fspath(path))


def _nfc(text):
    return unicodedata.normalize('NFC', text)


def _key(text):
    # Only a lookup key: two spellings with one key still have to be the same place (_same_place).
    return _nfc(text).casefold()


def _name_key(text):
    """Project names compare without case, Turkish dotted and dotless i included (İZMİR = izmir)."""
    return _nfc(text).translate(_I_FOLD).casefold()


_I_FOLD = str.maketrans({'İ': 'i', 'I': 'i', 'ı': 'i'})


def _same_place(left, right):
    """True when two spellings name the same location: the same text, or the file system says
    so (a case-insensitive volume, a Unicode form the volume does not tell apart). Text that only
    normalizes alike is not enough: some file systems keep NFC and NFD names as two folders. A
    spelling that names nothing is not the same place as anything."""
    if left == right:
        return True
    try:
        return os.path.samefile(left, right)
    except (OSError, ValueError):
        return False


_VOLUME_CACHE = {}


def _windows_stable_ids(path):  # pragma: no cover - Windows only
    """True only on a local NTFS or ReFS volume. FAT and exFAT derive the file index from the
    directory entry, so it changes on a move and can be handed to another folder; network shares
    may report zero or a value that is not stable across sessions."""
    try:
        import ctypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        buffer = ctypes.create_unicode_buffer(1024)
        if not kernel32.GetVolumePathNameW(ctypes.c_wchar_p(os.fspath(path)), buffer, 1024):
            return False
        root = buffer.value
        if root not in _VOLUME_CACHE:
            stable = False
            if not root.startswith('\\\\') and kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) in (2, 3):
                name = ctypes.create_unicode_buffer(64)
                if kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, None, None, None, name, 64):
                    stable = name.value.upper() in ('NTFS', 'REFS')
            _VOLUME_CACHE[root] = stable
        return _VOLUME_CACHE[root]
    except (OSError, AttributeError, ValueError):
        return False


def fs_id(path):
    """[device, inode] of a folder, or None when the volume gives no stable, nonzero id.
    None never matches anything, on either side of a comparison."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    if type(st.st_ino) is not int or st.st_ino <= 0 or type(st.st_dev) is not int:
        return None
    if os.name == 'nt' and not _windows_stable_ids(path):
        return None
    return [st.st_dev, st.st_ino]


def _darwin_volume_uuid(path, identity):
    """Read ATTR_VOL_UUID from the same directory whose device and inode we just sampled."""
    if sys.platform != 'darwin' or identity is None:
        return None
    import ctypes
    import struct
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            if [st.st_dev, st.st_ino] != identity:
                return None
            # Darwin sys/attr.h: five bitmaps with ATTR_VOL_INFO | ATTR_VOL_UUID.
            attrs = struct.pack('=HHIIIII', 5, 0, 0, 0x80040000, 0, 0, 0)
            result = ctypes.create_string_buffer(20)  # uint32 length, 16 UUID bytes
            if ctypes.CDLL(None).fgetattrlist(fd, attrs, result, len(result), 0) != 0:
                return None
            size, uuid = struct.unpack('=I16s', result.raw)
            return uuid.hex() if size == len(result) and any(uuid) else None
        finally:
            os.close(fd)
    except (OSError, AttributeError, ValueError):
        return None


def _same_identity(path, entry, current):
    if current is None or entry['fs_id'][1] != current[1]:
        return False
    if 'volume_uuid' in entry:
        return _darwin_volume_uuid(path, current) == entry['volume_uuid']
    return current == entry['fs_id']


def _valid_fs_id(value):
    return isinstance(value, list) and len(value) == 2 and all(type(part) is int for part in value) and value[1] > 0


def _ancestors(path):
    current = _real(path)
    while True:
        yield current
        parent = os.path.dirname(current)
        if parent == current:
            return
        current = parent


def _has_git(folder):
    # A directory (a checkout) or a file (a linked worktree or a submodule) both start a checkout.
    return os.path.lexists(os.path.join(folder, '.git'))


def _vault_owned(folder, vault):
    """Inside this vault, or inside any installed vault (its own hooks serve it)."""
    folder = Path(folder)
    vault = Path(vault)
    return (folder == vault or folder.is_relative_to(vault) or
            any((p / '.vesper-runtime.json').exists() for p in (folder, *folder.parents)))


def _name(text):
    clean = ''.join(c for c in str(text) if c.isalnum() or c in ' ._-').strip()[:NAME_LIMIT].strip()
    return clean or 'proje'


def _clean_link(value):
    """One grant: this folder object, under this name and id, with the sharing the person approved.
    `summary` is True only when the window showed the project block; anything else is False."""
    if not isinstance(value, dict):
        return None
    root, project, identity, minted = value.get('root'), value.get('project'), value.get('fs_id'), value.get('id')
    if (not isinstance(root, str) or not os.path.isabs(root) or any(c in root for c in '\r\n\x00') or
            not isinstance(project, str) or not project.strip() or len(project) > NAME_LIMIT or
            not _valid_fs_id(identity) or not isinstance(minted, str) or not _ID.fullmatch(minted)):
        return None
    link = {'root': root, 'project': project, 'fs_id': identity, 'id': minted,
            'summary': value.get('summary') is True, 'linked_at': value.get('linked_at')}
    if 'volume_uuid' in value:
        uuid = value['volume_uuid']
        if not isinstance(uuid, str) or not re.fullmatch(r'[0-9a-f]{32}', uuid) or uuid == '0' * 32:
            return None
        link['volume_uuid'] = uuid
    return link


def _read_registry(state, vault=None):
    """Read the grant list and any reason it cannot serve this vault. A missing file is no links."""
    path = os.path.join(os.fspath(state), REGISTRY)
    try:
        with open(path, encoding='utf-8') as source:
            data = json.load(source)
    except FileNotFoundError:
        return [], None
    except (OSError, ValueError):
        return [], 'unreadable'
    if not isinstance(data, dict) or type(data.get('schema')) is not int:
        return [], 'unreadable'
    if data['schema'] > SCHEMA:
        return [], 'too_new'
    if vault is not None and _other_installed_vault(data.get('vault'), vault):
        return [], 'other_vault'
    links = data.get('links')
    if not isinstance(links, list):
        return [], 'unreadable'
    return [link for link in map(_clean_link, links) if link], None


def read_links(state, vault=None, harness=None):
    """The links the bridge may serve; never raises (hook path)."""
    try:
        links, _ = _read_registry(state, vault)
        if links and vault is not None:
            record = _read_record(state)
            if _other_installed_vault(record.get('vault'), vault):
                return []
            profile = record.get('profiles', {}).get(harness)
            if profile:
                from vesper.bridge_paths import global_hook_path
                if str(global_hook_path(harness)) != profile:
                    return []
        return links
    except Exception:
        return []


def match(folder, links):
    """(link, reason) for one folder: walk up from it; the deepest link whose root names an
    ancestor decides. The same folder object there links, unless a git checkout of its own lies
    between (a submodule or a clone inside the project is a different project). Another object
    at that path is a replaced or restored folder: 'stale', and the walk stops there, so a linked
    parent's project never reaches a folder that was linked on its own."""
    if not links:
        return None, 'none'
    by_key = {}
    for link in links:
        by_key.setdefault(_key(link['root']), []).append(link)
    nested = None
    for current in _ancestors(folder):
        here = None
        for link in by_key.get(_key(current), ()):
            if not _same_place(current, link['root']):
                continue  # case-sensitive sibling: another folder that only looks alike
            here = fs_id(current) if here is None else here
            if not _same_identity(current, link, here):
                return None, 'stale'
            if nested is not None:
                return None, 'nested_git'
            return link, 'linked'
        if _has_git(current):
            nested = current
    return None, 'none'


def linked_root(folders, vault, links, home=None):
    """The one link that serves a session, or None. Every folder of the session (Antigravity sends
    several workspaces) must resolve to the same link; a vault-owned folder, a refused root
    (home, a disk root, a folder holding the vault) or any disagreement serves nothing."""
    if not links or not folders:
        return None
    found = None
    vault = Path(_real(vault))
    for folder in folders:
        if folder is None:
            return None
        folder = _real(folder)
        if _vault_owned(Path(folder), vault):
            return None
        link, _ = match(folder, links)
        if link is None or (found is not None and found['root'] != link['root']):
            return None
        found = link
    from vesper.bridge_paths import refused_root
    if refused_root(Path(found['root']), vault, home):
        return None
    return found


def _read_record(state):
    path = Path(state) / RECORD
    try:
        with path.open(encoding='utf-8') as source:
            data = json.load(source)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise KapiError('unreadable', 'Could not read gate install record: ' + str(path)) from exc
    if isinstance(data, dict) and type(data.get('schema')) is int and data['schema'] > SCHEMA:
        raise KapiError('too_new', 'Gate install record is from a newer Vesper version; update the vault first.')
    if (not isinstance(data, dict) or not isinstance(data.get('hooks'), dict)
            or not isinstance(data.get('skills'), dict) or not isinstance(data.get('profiles', {}), dict)):
        raise KapiError('unreadable', 'Could not read gate install record: ' + str(path))
    hooks, profiles, skills = data['hooks'], data.get('profiles', {}), data['skills']
    return {'vault': data.get('vault') if isinstance(data.get('vault'), str) else None,
            # harness -> the client settings file the hooks went into (CLAUDE_CONFIG_DIR, CODEX_HOME...)
            'hooks': {h: f for h, f in hooks.items() if h in HARNESSES and isinstance(f, str)},
            # Reused bridges pin a profile too, without giving Kapı ownership of their hooks.
            'profiles': {h: f for h, f in (profiles | hooks).items() if h in HARNESSES and isinstance(f, str)},
            'skills': {k: v for k, v in skills.items() if isinstance(k, str) and isinstance(v, str)}}


def _other_installed_vault(path, vault):
    """True when path names another vault that is still installed (a copy, not a move)."""
    return (isinstance(path, str) and not _same_place(path, str(vault)) and
            os.path.isfile(os.path.join(path, '.vesper-runtime.json')))

