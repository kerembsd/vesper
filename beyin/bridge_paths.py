"""Bridge path resolution, global settings reading, and hook command decoding (Layer 3)."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat

def working_directory(payload, harness):
    if harness == 'antigravity':
        # Antigravity sends no cwd and runs the hook in the hooks.json folder, so the first
        # workspace is the project: a cwd field or the process directory never stands in for it.
        paths = payload.get('workspacePaths')
        value = paths[0] if isinstance(paths, list) and paths else None
    else:
        value = payload.get('cwd')
        if value is None:
            value = os.environ.get('CLAUDE_PROJECT_DIR') if harness == 'claude' else None
        if value is None:
            try:
                value = os.getcwd()
            except OSError:
                return None
    if not isinstance(value, str) or not value:
        return None
    try:
        path = Path(value)
        return path.resolve(strict=True) if path.is_absolute() else None
    except (RuntimeError, OSError, ValueError):
        # Deleted process directories, invalid paths and symlink loops carry no origin.
        return None


def repo_root(cwd, roots):
    """The explicit --project-root that is one verified git repo and owns cwd, else None.

    Claude Code carries `cd`, so a subfolder is the same project as its root. Only a root that is
    itself a git repo counts (a plain folder or a generic container stays split per folder), the
    longest owning root wins, and a nested repo or worktree between cwd and the root keeps its own
    boundary.
    """
    if cwd is None:
        return None
    owners = [root for root in roots if cwd == root or cwd.is_relative_to(root)]
    if not owners:
        return None
    owner = max(owners, key=lambda root: len(root.parts))
    if cwd == owner:
        return None  # already the root: identity unchanged
    try:
        if not (owner / '.git').exists():
            return None
        folder = cwd
        while folder != owner:
            if (folder / '.git').exists():
                return None
            folder = folder.parent
    except OSError:
        return None
    return owner


def bridge_roots(harness, state, vault, home=None):
    """The --project-root folders of this state's own installed global bridge (read only, never executed)."""
    if harness not in ('claude', 'codex'):
        return []
    try:
        _, settings = _settings_snapshot(global_hook_path(harness, home=home))
        want = (Path(state).resolve(), Path(vault).resolve())
        events = settings.get('hooks', {})
        roots = []
        for groups in events.values() if isinstance(events, dict) else ():
            for group in groups if isinstance(groups, list) else ():
                handlers = group.get('hooks', [group]) if isinstance(group, dict) else ()
                for handler in handlers if isinstance(handlers, list) else ():
                    if not isinstance(handler, dict):
                        continue
                    for field in ('command', 'commandWindows'):
                        command = handler.get(field)
                        if not isinstance(command, str) or 'beyin_v3_bridge.py' not in _decoded_command(command):
                            continue
                        arguments = hook_arguments(command)
                        if _owner_binding(arguments) != want:
                            continue
                        for index, value in enumerate(arguments[:-1]):
                            if value == '--project-root':
                                path = Path(arguments[index + 1])
                                if path.is_absolute() and path.is_dir():
                                    roots.append(path.resolve())
        return list(dict.fromkeys(roots))
    except (OSError, ValueError, RuntimeError):
        return []


def origin(payload, harness, vault=None):
    cwd = working_directory(payload, harness)
    if cwd is None:
        return {}
    name = None
    if vault is not None:
        from beyin.projects import resolve_active_project
        name = resolve_active_project(vault, cwd)
    if not name:
        name = ''.join(c for c in cwd.name if c.isalnum() or c in ' ._-')[:80] or 'project'
    return dict(project=name, project_id=hashlib.sha256(str(cwd).encode()).hexdigest()[:24])


_PS_QUOTES = "'‘’‚‛"


_PS_ESCAPE = str.maketrans({quote: quote * 2 for quote in _PS_QUOTES})


def _powershell_literal(value):
    return "'" + str(value).translate(_PS_ESCAPE) + "'"


_POWERSHELL_GUARD_RE = re.compile(r"if \(-not \(Test-Path -LiteralPath '(?:[^']|'')*' -PathType Leaf\)\) \{ exit 0 \}; ")


def _powershell_unescape(value):
    for quote in _PS_QUOTES:
        value = value.replace(quote * 2, quote)
    return value


def global_hook_path(harness, home=None):
    if harness == 'opencode':
        return global_opencode_plugin_path(home=home)
    if home is not None:
        base = Path(home).resolve()
        if harness == 'antigravity':
            return base / '.gemini/config/hooks.json'
        elif harness == 'codex':
            return base / '.codex/hooks.json'
        elif harness == 'claude':
            return base / '.claude/settings.json'
        else:
            raise ValueError(f'Unsupported harness: {harness}')
    if harness == 'antigravity':
        return Path.home().resolve() / '.gemini/config/hooks.json'
    elif harness == 'codex':
        custom = os.environ.get('CODEX_HOME')
        return Path(custom).resolve() / 'hooks.json' if custom else Path.home().resolve() / '.codex/hooks.json'
    elif harness == 'claude':
        custom = os.environ.get('CLAUDE_CONFIG_DIR')
        return Path(custom).resolve() / 'settings.json' if custom else Path.home().resolve() / '.claude/settings.json'
    else:
        raise ValueError(f'Unsupported harness: {harness}')


def global_opencode_plugin_path(home=None):
    if home is not None:
        config = Path(home).resolve() / '.config'
    else:
        config = Path(os.environ.get('XDG_CONFIG_HOME') or (Path.home() / '.config')).resolve()
    return config / 'opencode/plugins/beyin-v3-bridge.js'


def _global_json_stat(path):
    try:
        current = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(current.st_mode):
        raise OSError('Global settings changed before write')
    return current


def _global_json_stamp(current):
    if current is None:
        return None
    # Windows path stat and descriptor fstat can use different meanings for
    # ctime on the same file (CPython #157671). Compare creation time on both.
    identity_time = (getattr(current, 'st_birthtime_ns', current.st_ctime_ns)
                     if os.name == 'nt' else current.st_ctime_ns)
    return (current.st_dev, current.st_ino, current.st_nlink, current.st_mode,
            current.st_mtime_ns, identity_time, current.st_size)


def _global_json_snapshot(path):
    resolved = path.resolve()
    return resolved, _global_json_stamp(_global_json_stat(resolved))


def hook_arguments(command: str) -> list:
    """Arguments of one installed hook command: POSIX shell text or the Windows EncodedCommand."""
    import base64
    import re
    import shlex
    match = re.search(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", command, re.I)
    if match:
        try:
            script = base64.b64decode(match.group(1), validate=True).decode("utf-16le")
        except (ValueError, UnicodeError):
            return []
        guard = _POWERSHELL_GUARD_RE.match(script)
        script = script[guard.end():] if guard else script
        return [_powershell_unescape(item) for item in re.findall(r"'((?:[^']|'')*)'", script)]
    try:
        arguments = shlex.split(command)
    except ValueError:
        return []
    # The fail-open guard of shell_command: `test -f <script> && exec <argv> ; exit 0`.
    if arguments[:2] == ['test', '-f'] and arguments[3:5] == ['&&', 'exec'] and arguments[-3:] == [';', 'exit', '0']:
        return arguments[5:-3]
    return arguments


def _owner_binding(arguments):
    if not isinstance(arguments, list) or not all(isinstance(arg, str) for arg in arguments):
        return None
    paths = []
    for flag in ('--state', '--vault'):
        if arguments.count(flag) != 1 or arguments.index(flag) + 1 >= len(arguments):
            return None
        try:
            path = Path(arguments[arguments.index(flag) + 1])
            if not path.is_absolute():
                return None
            paths.append(path.resolve())
        except (OSError, ValueError, RuntimeError):
            return None
    return tuple(paths)


def _decoded_command(command):
    if not isinstance(command, str):
        return ""
    match = re.search(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", command, re.IGNORECASE)
    if match:
        try:
            return base64.b64decode(match.group(1)).decode("utf-16le")
        except Exception:
            pass
    return command


def _read_global_settings(path):
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise ValueError('Cannot read global settings; preserved') from exc
    if not isinstance(data, dict):
        raise ValueError('Global settings must be a JSON object; preserved')
    return data


def _check_snapshot(path, snapshot):
    if _global_json_snapshot(path) != snapshot:
        raise OSError('Global settings changed before write')


def _settings_snapshot(path):
    snapshot = _global_json_snapshot(path)
    settings = _read_global_settings(snapshot[0])
    _check_snapshot(path, snapshot)
    return snapshot, settings


def _same_directory(a, b):
    # Two spellings of one directory (case-insensitive volumes, Windows short names) must agree.
    try:
        return os.path.samefile(a, b)
    except OSError:
        return Path(a) == Path(b)


def refused_root(root, vault, home=None):
    # A project root this broad would make the bridge active across the whole machine.
    root = Path(root)
    vault = Path(vault)
    home = Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
    if root == Path(root.anchor) or os.path.ismount(root):
        return 'filesystem root or mount point'
    if any(_same_directory(root, p) for p in (home, *home.parents)):
        return 'home directory or one of its parents'
    if any(_same_directory(root, p) for p in (vault, *vault.parents)):
        return 'contains the vault'
    return None

