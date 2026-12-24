"""Zero-dependency shared low-level utilities for Vesper.

This module must never import any other vesper module so it remains a pure leaf
in the dependency graph.
"""
import ctypes
from datetime import datetime
import errno
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import time

MAX_RECORD_DEPTH = 64

def _inside(path, folder):
    try:
        return path == folder or folder in path.parents
    except (TypeError, ValueError):
        return False


def find_executable(name, vault=None):
    """Absolute path of `name` from absolute PATH entries only, never cwd or vault."""
    try:
        cwd = Path.cwd().resolve()
    except OSError:
        cwd = None
    try:
        root = Path(vault).resolve() if vault is not None else None
    except (OSError, RuntimeError):
        root = None
    names = [name]
    if os.name == 'nt':
        exts = [ext for ext in os.environ.get('PATHEXT', '.COM;.EXE;.BAT;.CMD').split(os.pathsep) if ext.strip()]
        if not any(name.lower().endswith(ext.lower()) for ext in exts):
            names = [name + ext for ext in exts]
    for entry in (os.environ.get('PATH') or os.defpath).split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry) or (os.name == 'nt' and not os.path.splitdrive(entry)[0]):
            continue
        for candidate in names:
            full = os.path.join(entry, candidate)
            try:
                if not os.path.isfile(full) or not os.access(full, os.X_OK):
                    continue
                real = Path(full).resolve()
                folder = Path(entry).resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            if (cwd is not None and folder == cwd) or (root is not None and (_inside(real, root) or _inside(folder, root))):
                continue
            return full
    return None


def find_git(vault=None):
    """The git executable for `vault`: from absolute PATH entries, never vault or cwd."""
    return find_executable('git', vault)

# --- Markdown code-block masking (from lint) ---
FENCE_PATTERN = re.compile(r" {0,3}(`{3,}|~{3,})")


BACKTICK_RUN_PATTERN = re.compile(r"`+")


def _inline_code_candidates(line):
    """Yield each valid backtick opener and its next same-length closer, including overlaps."""
    runs = [match.span() for match in BACKTICK_RUN_PATTERN.finditer(line)]
    closer, openers, later = [None] * len(runs), [0] * len(runs), {}
    for index in range(len(runs) - 1, -1, -1):
        start, stop = runs[index]
        before = start
        while before and line[before - 1] == "\\":
            before -= 1
        # Outside code an odd backslash escapes the first opening tick. Inside, all ticks close literally.
        opener = start + (start - before) % 2
        openers[index] = opener
        closer[index] = later.get(stop - opener)
        later[stop - start] = index
    for opener, end in zip(openers, closer):
        if end is not None:
            yield opener, runs[end][1]


def _blank_inline_code(line):
    """Blank code spans in opening order, leaving unmatched runs as text."""
    parts, kept = [], 0
    for start, stop in _inline_code_candidates(line):
        if start >= kept:
            parts += [line[kept:start], " " * (stop - start)]
            kept = stop
    return "".join(parts) + line[kept:]


def _lines_outside_code(text, *, blank_inline_code=True):
    """Yield (line number, line) pairs outside fences, masking inline code by default."""
    fence = None
    for line_idx, line in enumerate(text.splitlines(), 1):
        opener = FENCE_PATTERN.match(line)
        if fence is not None:
            if (opener and opener.group(1)[0] == fence[0] and len(opener.group(1)) >= len(fence)
                    and not line[opener.end():].strip()):
                fence = None
            continue
        if opener:
            fence = opener.group(1)
            continue
        if blank_inline_code:
            line = _blank_inline_code(line)
        yield line_idx, line

# --- Atomic I/O and frontmatter parsing (from sync & projections) ---


def _hash(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def _read_only(path):
    """True only for a file that carries the Windows read-only attribute.

    Read from the file's own attributes: os.access also answers False for a target it cannot
    query at all, such as one pending deletion, and that one is worth a retry.
    """
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _safe_replace(source, destination):
    """os.replace with the retries of _retry_sharing."""
    _retry_sharing(os.replace, source, destination)


def _retry_sharing(operation, source, destination):
    """A rename, retried briefly only for a Windows sharing violation.

    An antivirus scan, the search indexer or an editor can hold the target open for a few
    milliseconds there (WinError 5/32/33): four retries, 225 ms in all. A POSIX
    PermissionError is a real EACCES/EPERM and is raised at once, as is any other error and
    WinError 5 for a read-only target, which no wait will lift (#230).
    """
    attempts = 5 if os.name == 'nt' else 1
    for attempt in range(attempts):
        try:
            operation(source, destination)
            return
        except PermissionError as exc:
            if (attempt == attempts - 1 or getattr(exc, 'winerror', None) not in (5, 32, 33)
                    or _read_only(destination)):
                raise
            time.sleep(0.015 * (2 ** attempt))


def atomic(path, text, *, prepare_replace=None, before_replace=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.vesper-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(text)
            handle.flush()
            if prepare_replace is not None:
                prepare_replace(Path(name))
            os.fsync(handle.fileno())
        if before_replace is not None:
            before_replace()
        _safe_replace(name, path)
        try:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            # Windows does not expose directory fsync through this API.
            pass
    finally:
        if os.path.exists(name):
            os.unlink(name)






































SOURCE_MAX_BYTES = 16 * 1024 * 1024


SOURCE_TOO_LARGE = 'source too large to index (over 16 MiB); split it or move it out of the vault'


def _check_source_size(size):
    if size > SOURCE_MAX_BYTES:
        raise ValueError(SOURCE_TOO_LARGE)


def _has_conflict_markers(text):
    """True when a merge left <<<<<<< / ======= / >>>>>>> in order (#205).

    Code fences are not skipped: a real conflict inside a note's code block must not reach context,
    and a quoted example costs only a visible warning.
    """
    stage = 0
    for line in text.splitlines():
        if stage == 0 and line.startswith('<<<<<<<'):
            stage = 1
        elif stage == 1 and line.rstrip() == '=======':
            stage = 2
        elif stage == 2 and line.startswith('>>>>>>>'):
            return True
    return False


# --- Regular file reading and source filtering (from recap & writelog) ---
MAX_READ_BYTES = 4 * 1024 * 1024


def _is_link_or_reparse(info) -> bool:
    """True for symlinks, Windows directory junctions, or any other reparse point."""
    return (
        stat.S_ISLNK(info.st_mode)
        or bool(getattr(info, 'st_reparse_tag', 0))
        or bool(getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0))
    )


def _safe_regular_file(path: Path, vault: Path, *, max_bytes: int = MAX_READ_BYTES) -> bool:
    """Verify every component from vault to path has no symlink/reparse and target is a bounded file."""
    try:
        vault_root = vault.resolve()
        rel = path.relative_to(vault_root)
    except (OSError, ValueError):
        return False
    current = vault_root
    for part in rel.parts:
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return False
        if _is_link_or_reparse(info):
            return False
    try:
        final_info = os.lstat(path)
        if _is_link_or_reparse(final_info) or not stat.S_ISREG(final_info.st_mode):
            return False
        if final_info.st_nlink > 1 or final_info.st_size > max_bytes:
            return False
        return path.resolve().is_relative_to(vault_root)
    except (OSError, ValueError):
        return False



def _regular_bytes(path, limit):
    """The bytes of the regular file at `path`, at most `limit` of them; FileNotFoundError when it is missing.

    Restore journals and backups live in the vault, where a synced or unpacked folder can put a named pipe,
    socket or device under their names. Opening one must not wait (often under the vault-wide writer lock),
    so the entry is opened without blocking or following a final link and checked before anything is read."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError('expected a regular file')
    flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) |
             getattr(os, 'O_NONBLOCK', 0))
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError('symlink or junction path rejected') from None
        raise
    with os.fdopen(fd, 'rb') as handle:
        info = os.fstat(handle.fileno())  # the entry can be swapped after lstat
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('expected a regular file')
        if info.st_size > limit:
            raise ValueError('file too large')
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('file too large')
    return raw

# --- Remote policy and card heading helpers (from jev) ---




















def _card_heading(head, limit, overlap):
    """Keep the maintainer's bounded, query-matching heading window."""
    if len(head) <= limit:
        return head
    windows = [head[:limit]]
    for match in re.finditer(r'\S+', head):
        if overlap(match.group()):
            start = max(0, match.end() - limit)
            windows.append(head[start:start + limit])
    return max(windows, key=overlap)

# --- Retention constants (from retention) ---
EVENT_RETENTION_DAYS = 30


PRUNE_BATCH = 500

# --- Windows security metadata helpers (from bridge) ---
_SE_DACL_AUTO_INHERITED = 0x0400


def _windows_security_descriptor(path, parts):
    """Self-relative security descriptor of path restricted to parts (owner 0x1, group 0x2, DACL 0x4)."""
    import ctypes
    from ctypes import wintypes

    security = ctypes.WinDLL('advapi32', use_last_error=True).GetFileSecurityW
    name = ctypes.c_wchar_p(str(path))
    size = wintypes.DWORD()
    if not security(name, parts, None, 0, ctypes.byref(size)) and not size.value:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_string_buffer(size.value)
    if not security(name, parts, buffer, len(buffer), ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    raw = buffer.raw
    control = int.from_bytes(raw[2:4], 'little')
    if control & _SE_DACL_AUTO_INHERITED:
        raw = raw[:2] + (control & ~_SE_DACL_AUTO_INHERITED).to_bytes(2, 'little') + raw[4:]
    return raw


def _windows_label(path):
    """The mandatory integrity label entries of path, b'' without one."""
    raw = _windows_security_descriptor(path, 0x10)  # LABEL_SECURITY_INFORMATION
    # Only the entries: header flags can differ between two files that carry no label.
    start = int.from_bytes(raw[12:16], 'little')
    return raw[start + 8:start + int.from_bytes(raw[start + 2:start + 4], 'little')] if start else b''


def _windows_owner_name(path):
    r"""Best-effort Windows account name (DOMAIN\Name or SID string) for path's owner."""
    try:
        import ctypes
        from ctypes import wintypes

        raw = _windows_security_descriptor(path, 0x01)
        advapi = ctypes.WinDLL('advapi32', use_last_error=True)

        get_owner = advapi.GetSecurityDescriptorOwner
        get_owner.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.BOOL),
        ]
        get_owner.restype = wintypes.BOOL

        sid = ctypes.c_void_p()
        defaulted = wintypes.BOOL()
        if not get_owner(raw, ctypes.byref(sid), ctypes.byref(defaulted)) or not sid.value:
            return None

        lookup = advapi.LookupAccountSidW
        lookup.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_wchar_p,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
        ]
        lookup.restype = wintypes.BOOL

        name_len = wintypes.DWORD(0)
        domain_len = wintypes.DWORD(0)
        sid_type = wintypes.DWORD(0)
        lookup(
            None,
            sid,
            None,
            ctypes.byref(name_len),
            None,
            ctypes.byref(domain_len),
            ctypes.byref(sid_type),
        )
        if name_len.value:
            name_buf = ctypes.create_unicode_buffer(name_len.value)
            domain_buf = ctypes.create_unicode_buffer(max(domain_len.value, 1))
            if lookup(
                None,
                sid,
                name_buf,
                ctypes.byref(name_len),
                domain_buf,
                ctypes.byref(domain_len),
                ctypes.byref(sid_type),
            ):
                return f'{domain_buf.value}\\{name_buf.value}' if domain_buf.value else name_buf.value

        convert_sid = advapi.ConvertSidToStringSidW
        convert_sid.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        convert_sid.restype = wintypes.BOOL
        str_ptr = ctypes.c_void_p()
        if convert_sid(sid, ctypes.byref(str_ptr)) and str_ptr.value:
            try:
                return ctypes.wstring_at(str_ptr.value)
            finally:
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                local_free = kernel.LocalFree
                local_free.argtypes = [ctypes.c_void_p]
                local_free.restype = ctypes.c_void_p
                local_free(str_ptr)
    except Exception:
        return None
    return None


def _copy_windows_security_metadata(source, staged):
    r"""Give the staged file the note's own owner (when permitted), primary group and DACL.

    A note that another session wrote keeps that session's primary group (#1518) and
    possibly its default owner (#1600, e.g. BUILTIN\Administrators vs. the user in
    elevated vs. non-elevated sessions). Copying the note's group and DACL makes the
    replacement keep the note's own access metadata. Owner assignment is attempted
    best-effort: Windows only permits setting owners allowed by the current token,
    and the comparison that follows still refuses replacement if the owner remains
    different.
    """
    import ctypes
    from ctypes import wintypes

    set_security = None

    def _apply(parts, descriptor):
        nonlocal set_security
        if set_security is None:
            set_security = ctypes.WinDLL('advapi32', use_last_error=True).SetFileSecurityW
            set_security.argtypes = [ctypes.c_wchar_p, wintypes.DWORD, ctypes.c_void_p]
            set_security.restype = wintypes.BOOL
        return bool(set_security(str(staged), parts, descriptor))

    descriptor = _windows_security_descriptor(source, 0x06)  # group + DACL
    # Write nothing when the staged file already matches. A volume without Windows ACLs
    # (FAT, exFAT, some virtual drives) can refuse SetFileSecurityW, and its notes passed
    # the comparison before this copy existed.
    if descriptor != _windows_security_descriptor(staged, 0x06):
        if not _apply(0x06, descriptor):
            raise ctypes.WinError(ctypes.get_last_error())

    owner = _windows_security_descriptor(source, 0x01)  # owner
    if owner != _windows_security_descriptor(staged, 0x01):
        try:
            # The gate does not see integrity labels. A note with its own label keeps the owner
            # refusal: the replacement would drop the label and with it a client's access.
            if _windows_label(source) == _windows_label(staged):
                _apply(0x01, owner)
        except OSError:
            pass


def _check_windows_replacement_metadata(source, staged):
    """Refuse a rename if it would discard Windows access metadata or named streams."""
    import ctypes
    from ctypes import wintypes

    # Preserve the combined owner/group/DACL decision; partial reads only explain a refusal.
    if _windows_security_descriptor(source, 0x07) != _windows_security_descriptor(staged, 0x07):
        try:
            owner_only = (_windows_security_descriptor(source, 0x06) ==
                          _windows_security_descriptor(staged, 0x06) and
                          _windows_security_descriptor(source, 0x01) !=
                          _windows_security_descriptor(staged, 0x01))
        except OSError:
            owner_only = False
        if owner_only:
            source_owner = _windows_owner_name(source)
            staged_owner = _windows_owner_name(staged)
            target_owner = staged_owner or '<user>'
            if target_owner.startswith('S-1-'):
                # An account name that did not resolve; icacls takes a numeric SID only after '*'.
                target_owner = '*' + target_owner
            detail = (
                f' (source: {source_owner}, staged: {staged_owner})'
                if source_owner and staged_owner
                else ''
            )
            raise OSError(
                f'Windows replacement has a different owner than the source ({source}){detail}; '
                f'source preserved. Set the owner to match the current session, then rerun: '
                f'icacls "{source}" /setowner "{target_owner}"'
            )
        try:
            group_only = (_windows_security_descriptor(source, 0x05) ==
                          _windows_security_descriptor(staged, 0x05))
        except OSError:
            group_only = False
        if group_only:
            raise OSError('Windows replacement has a different primary group than the source (owner and DACL match); '
                          'source preserved. Set the primary group to the current user, then rerun: '
                          '$a = Get-Acl -LiteralPath "<file>"; '
                          '$a.SetGroup([System.Security.Principal.NTAccount]"$env:USERDOMAIN\\$env:USERNAME"); '
                          'Set-Acl -LiteralPath "<file>" -AclObject $a')
        raise OSError('Windows replacement has different access metadata; source preserved')

    class StreamData(ctypes.Structure):
        _fields_ = [('size', ctypes.c_longlong), ('name', wintypes.WCHAR * 296)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    find_first = kernel.FindFirstStreamW
    find_first.restype = wintypes.HANDLE
    info = StreamData()
    found = find_first(ctypes.c_wchar_p(str(source)), 0, ctypes.byref(info), 0)
    if found == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error not in (38, 87):  # No streams or the file system does not support them.
            raise ctypes.WinError(error)
        return
    handle = wintypes.HANDLE(found)
    try:
        if info.name != '::$DATA' or kernel.FindNextStreamW(handle, ctypes.byref(info)):
            raise OSError('Windows source has alternate data streams; preserved')
        if ctypes.get_last_error() != 38:  # ERROR_HANDLE_EOF
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.FindClose(handle)

# --- Receipt header formatting (from companion) ---
def receipt_header(session):
    """Current local wall time with an explicit offset; never inferred from client input."""
    now = datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %z')
    return f'Receipt session={session}; now={now}; '
