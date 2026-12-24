"""Gate: link a project folder to this vault from inside it, once, with a local confirmation.

The project stays where it is, in its own git; Vesper writes nothing into it. A link is one entry in
a machine-local registry beside this vault's state (<state>/kapi.json). The global bridge reads its
project roots from there as well as from its command line, so linking or unlinking never rewrites
client settings. `gate setup` is the one-time step that puts the bridge in the clients and a small
`vesper-link` skill beside them, so "use my memory here" works in any folder.

Scope is accident protection, not a security boundary: an agent with a shell can read the vault or
edit this registry directly. The window is an explicit local confirmation, not proof that a person
clicked it. Stdlib only; the hook path reads the registry and never writes it.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import re
import secrets
import stat
import unicodedata
from vesper.gate_links import HARNESSES, KapiError, NAME_LIMIT, RECORD, REGISTRY, SCHEMA, SUMMARY_CHARS, _ID, _I_FOLD, _VOLUME_CACHE, _ancestors, _clean_link, _darwin_volume_uuid, _has_git, _key, _name, _name_key, _nfc, _other_installed_vault, _read_record, _read_registry, _real, _same_identity, _same_place, _valid_fs_id, _vault_owned, _windows_stable_ids, fs_id, linked_root, match, read_links

LOCK = 'kapi.lock'
# The project block a linked folder may receive: the window previews it with this same cap.
SKILL = 'vesper-link'
SKILL_MARKER = '<!-- vesper-gate: written by vesper.py gate setup, removed by vesper.py gate remove -->'
LABELS = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity'}




# --- folders and file system identity -----------------------------------------------------

































# --- registry ------------------------------------------------------------------------------







def _atomic_write(path, value):
    _write_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def _write_bytes(path, data):
    path = os.fspath(path)
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(50):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:  # Windows: a reader holds the target open for a moment
                if attempt == 49:
                    raise
                time.sleep(0.02)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class _Lock:
    """One exclusive advisory lock per registry change: flock on POSIX, msvcrt on Windows. Separate
    opens conflict even inside one process, so threads exclude each other too. The lock file is
    never deleted: a waiter could otherwise lock a file nobody else sees."""

    def __init__(self, state, seconds=10.0):
        self.path = os.path.join(os.fspath(state), LOCK)
        self.seconds = seconds
        self.handle = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.handle = open(self.path, 'a+b')
        deadline = time.monotonic() + self.seconds
        while True:
            try:
                if os.name == 'nt':  # pragma: no cover - Windows only
                    import msvcrt
                    self.handle.seek(0)
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() > deadline:
                    self.handle.close()
                    raise KapiError('busy', 'Gate registry is locked by another process; try again shortly.')
                time.sleep(0.02)

    def __exit__(self, *exc):
        try:
            if os.name == 'nt':  # pragma: no cover - Windows only
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self.handle.close()
        return False


def _stored_vault(state, name):
    try:
        with open(os.path.join(os.fspath(state), name), encoding='utf-8') as source:
            value = json.load(source).get('vault')
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def owner_guard(vault, state):
    """Refuse when this state's Kapı belongs to another vault that is still installed: a copied
    vault that kept the state pin must not change the original's links, hooks or skill. A moved
    vault (the recorded folder is gone) passes."""
    for name in (REGISTRY, RECORD):
        other = _stored_vault(state, name)
        if _other_installed_vault(other, Path(_real(vault))):
            raise KapiError('other_vault', 'This state folder\'s gate registry belongs to another vault: ' + other +
                            '. If you copied the vault, install the copy with install.py and its own state folder.')


def _change_links(state, change, vault=None):
    """change(links) -> (links, value) on the newest registry, under the lock."""
    with _Lock(state):
        if vault is not None:
            owner_guard(vault, state)
        links, problem = _read_registry(state)
        if problem == 'too_new':
            raise KapiError('too_new', 'Gate registry is from a newer Vesper version; update the vault first.')
        if problem == 'unreadable':
            raise KapiError('unreadable', 'Could not read gate registry: ' + os.path.join(os.fspath(state), REGISTRY))
        updated, value = change(links)
        if updated == links:
            return value
        data = {'schema': SCHEMA, 'links': updated}
        if vault is not None:
            data['vault'] = str(Path(_real(vault)))
        elif _stored_vault(state, REGISTRY):
            data['vault'] = _stored_vault(state, REGISTRY)
        _atomic_write(os.path.join(os.fspath(state), REGISTRY), data)
    return value


# --- resolution (hook path) ----------------------------------------------------------------







def folder_context(vault, state, target=None):
    """Read the same grant-scoped block as the bridge without starting a client session."""
    folder = _real(target if target is not None else os.getcwd())
    owner_guard(vault, state)
    links, problem = _read_registry(state, vault)
    if problem:
        raise KapiError(problem, 'Gate registry unreadable. Check it with vesper.py status.')
    if not os.path.isdir(folder):
        raise KapiError('missing', 'Folder not found: ' + folder)
    chosen = linked_root([folder], vault, links)
    if chosen is None:
        raise KapiError('not_linked', 'No valid gate link for this folder. Check it with vesper.py status.')
    import vesper.bridge as bridge
    enabled = chosen['summary'] and bridge.read_project_context(state)
    block = bridge.project_block(vault, state, chosen) if enabled else ''
    return {'status': 'ready' if block else ('empty' if enabled else 'disabled'),
            'project': chosen['project'], 'context': block}


# --- the confirmation window ---------------------------------------------------------------

_MAC_DIALOG = ('on run argv\n'
               'activate\n'
               'set r to display dialog (item 1 of argv) with title (item 2 of argv) '
               'buttons {item 3 of argv, item 4 of argv} default button 1 cancel button 1 '
               'giving up after 590 with icon caution\n'
               'if gave up of r then return "VAZGEC"\n'
               'if button returned of r is (item 4 of argv) then return "BAGLA"\n'
               'return "VAZGEC"\n'
               'end run')

# Runs in a child process: a Tk that cannot start (a sandbox, no display) may abort the process.
_TK_DIALOG = r'''
import sys
try:
    import tkinter as tk
except ImportError:
    sys.exit(3)
body, title, no, yes = sys.argv[1:5]
answer = []
root = tk.Tk()
root.title(title)
root.resizable(False, False)
try:
    root.attributes('-topmost', True)
except Exception:
    pass
frame = tk.Frame(root, padx=18, pady=14)
frame.pack()
tk.Label(frame, text=body, justify='left', anchor='w', wraplength=620).pack(anchor='w')
buttons = tk.Frame(frame, pady=10)
buttons.pack(anchor='e')
def done(value):
    answer.append(value)
    root.destroy()
decline = tk.Button(buttons, text=no, width=12, default='active', command=lambda: done(False))
decline.pack(side='right', padx=4)
decline.bind('<Return>', lambda event: done(False))
tk.Button(buttons, text=yes, width=12, command=lambda: done(True)).pack(side='right')
root.protocol('WM_DELETE_WINDOW', lambda: done(False))
root.bind('<Escape>', lambda event: done(False))
root.after(50, lambda: (root.lift(), decline.focus_force()))
root.after(590000, lambda: done(False))
root.mainloop()
sys.stdout.write('BAGLA' if answer == [True] else 'VAZGEC')
'''

WINDOW_TITLE = 'Vesper: link folder'
NO, YES = 'Cancel', 'Link'


def _run(argv, **options):
    if os.name == 'nt':  # pragma: no cover - Windows only
        options['creationflags'] = 0x08000000  # CREATE_NO_WINDOW: no console flash, Tk still shows
    return subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=600, **options)


def ask_window(body, title=WINDOW_TITLE):
    """'yes', 'no' or 'unavailable'. Never answers for the person: no window means no link."""
    try:
        if sys.platform == 'darwin':
            result = _run(['/usr/bin/osascript', '-e', _MAC_DIALOG, '--', body, title, NO, YES])
            if result.returncode == 0:
                return 'yes' if result.stdout.decode('utf-8', 'replace').strip() == 'BAGLA' else 'no'
            return 'no' if b'(-128)' in result.stderr else 'unavailable'
        if sys.platform.startswith('linux') and not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
            return 'unavailable'
        result = _run([sys.executable, '-I', '-c', _TK_DIALOG, body, title, NO, YES])
        if result.returncode == 0:
            return 'yes' if result.stdout.decode('utf-8', 'replace').strip() == 'BAGLA' else 'no'
        if os.name == 'nt' or result.returncode != 3:
            return 'unavailable'
        shown = body.replace('\\', '\\\\')
        # Only the system copies: a helper found through the caller's PATH could be anyone's.
        for tool, argv in (('zenity', ['--question', '--default-cancel', '--no-markup', '--title', title, '--text', shown,
                                       '--ok-label', YES, '--cancel-label', NO]),
                           ('kdialog', ['--title', title, '--default', NO, '--menu', shown, 'no', NO, 'yes', YES])):
            path = os.path.join('/usr/bin', tool)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                result = _run([path, *argv])
                if result.returncode != 0:
                    return 'no' if result.returncode == 1 else 'unavailable'
                # KDialog --menu selects a display label by default and prints the selected tag.
                if tool == 'kdialog' and result.stdout.strip() != b'yes':
                    return 'no'
                return 'yes'
        return 'unavailable'
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 'unavailable'


# --- bagla / ayir / durum ------------------------------------------------------------------

def command_hint(vault, *arguments):
    """A pasteable command for the native shell (PowerShell on Windows)."""
    argv = [sys.executable, str(Path(vault) / 'vesper.py'), *arguments]
    if os.name != 'nt':
        return shlex.join(argv)
    from vesper.bridge_paths import _powershell_literal
    return '& ' + ' '.join(_powershell_literal(value) for value in argv)


def _project_root(folder):
    """The top of the git checkout the folder is in, else the folder itself."""
    for current in _ancestors(folder):
        if _has_git(current):
            return current
    return _real(folder)


def _refusal(root, vault, state):
    """Why this folder cannot be a project root, or None."""
    from vesper.bridge_paths import refused_root
    vault = Path(_real(vault))
    path = Path(root)
    if _vault_owned(path, vault):
        return 'This folder is inside a Vesper vault; the vault\'s own hooks already run there.'
    broad = refused_root(path, vault)
    if broad or Path(_real(state)).is_relative_to(path):
        return ('This folder is too broad to be a project root (' + (broad or 'contains the Vesper state folder') +
                '). Retry inside the project\'s own folder.')
    if fs_id(path) is None:
        return ('Could not read this folder\'s persistent disk identity (may be a network drive or exFAT). '
                'This version cannot recognize it reliably; link the project from a local disk.')
    return None


def _state_writable(state):
    try:
        os.makedirs(os.fspath(state), exist_ok=True)
        with open(os.path.join(os.fspath(state), LOCK), 'a+b'):
            pass
        probe = tempfile.NamedTemporaryFile(dir=os.fspath(state), prefix='.kapi-yazma-', delete=True)
        probe.close()
        return True
    except OSError:
        return False


def _shared_lines(vault, state, candidate):
    """What a session in this folder receives under this grant, as the window shows it; read only."""
    lines = ['New sessions opened in this folder receive from Vesper:',
             '- The Vesper CLI command (with its path on this machine) and a reminder to write a short receipt at session end',
             '- Count of due reviews and the date of the oldest one']
    if candidate['summary']:
        lines.append('- Latest session summary recorded under this link (none yet; only this link\'s own summary, '
                     'no other project or tasks)')
    else:
        lines.append('- No project summary (disabled for this link; re-link if enabled later)')
    lines.append('With the Vesper CLI the agent can search across all of Vesper (private notes are excluded) '
                 'and read notes whose path it knows.')
    lines.append('Conversations already open in this folder may also record receipts to Vesper after linking.')
    return lines


def window_text(vault, state, candidate, notes=()):
    return '\n'.join(['Link this folder to Vesper:', candidate['root'], 'Project name in Vesper: ' + candidate['project'],
                      'Subfolders belong to this project too, except nested git repositories.', '',
                      *_shared_lines(vault, state, candidate), '',
                      'Written to Vesper: session summaries and notes saved by the agent.',
                      'No files are written into the project folder or git repository.',
                      *notes,
                      'To undo, run in that folder: vesper.py unlink. This stops automatic injection; '
                      'manual CLI lookup remains available.'])


def _covers(outer, inner):
    """True when inner is outer or inside it, by text or by the file system."""
    return any(_same_place(current, outer) for current in _ancestors(inner)) or Path(inner).is_relative_to(outer)


def link(vault, state, target=None, name=None, confirm=ask_window):
    """Link the project folder at or above target after the person confirms in a local window.

    The grant saved is exactly what the window showed: this folder object, this name, a new id
    (history of an earlier project at this path is not inherited), and the project block only if
    the window included it. Links never nest, so `ayir` always ends what it names."""
    vault, state = Path(vault), Path(state)
    folder = _real(target if target is not None else os.getcwd())
    if not os.path.isdir(folder):
        raise KapiError('missing', 'Folder not found: ' + folder)
    root = _project_root(folder)
    if root != folder and _refusal(root, vault, state):
        from vesper.bridge_paths import refused_root
        holds = Path(_real(vault)).is_relative_to(root) or Path(_real(state)).is_relative_to(root)
        if holds or refused_root(Path(root), Path(_real(vault))) not in ('filesystem root or mount point',
                                                                           'home directory or one of its parents'):
            # A checkout that holds the vault or the state (a home dotfiles repo tracking the vault
            # included), or sits inside a vault, is refused as a whole: linking a subfolder would
            # still put Beyin's writes into that repository.
            raise KapiError('refused', _refusal(root, vault, state))
        root = folder  # only a checkout as wide as home or a disk (a dotfiles repo) falls back
    reason = _refusal(root, vault, state)
    if reason:
        raise KapiError('refused', reason)
    identity = fs_id(root)
    owner_guard(vault, state)
    links, problem = _read_registry(state)
    if problem:
        raise KapiError(problem, 'Gate registry is unreadable or from a newer version: ' + str(state / REGISTRY))
    for existing in links:
        if _same_place(existing['root'], root) and _same_identity(root, existing, identity):
            return {'status': 'already', 'root': root, 'project': existing['project']}
    for other in links:
        if _same_place(other['root'], root):
            continue
        if _covers(other['root'], root):
            raise KapiError('nested', 'This folder is already inside linked project "' + other['project'] + '" (' +
                            other['root'] + '); its subfolders belong to that project.')
        if _covers(root, other['root']):
            raise KapiError('nested', 'This folder already contains a linked folder: "' + other['project'] + '" (' +
                            other['root'] + '). Unlink it first or use it directly.')
    if not _state_writable(state):
        raise KapiError('unavailable', 'Vesper cannot write to its state directory from this session (possible sandbox). '
                        'Run in your own terminal:\n  ' + command_hint(vault, 'link', folder))
    import vesper.bridge as bridge
    taken = {_name_key(other['project']) for other in links if not _same_place(other['root'], root)}
    project = base = _name(name if name else os.path.basename(root))
    number = 2
    while _name_key(project) in taken:
        suffix = ' ' + str(number)
        project = base[:NAME_LIMIT - len(suffix)] + suffix
        number += 1
    candidate = {'root': root, 'project': project, 'fs_id': identity, 'id': 'prj_' + secrets.token_hex(12),
                 'summary': bridge.read_project_context(state)}
    volume = _darwin_volume_uuid(root, identity)
    if volume is not None:
        candidate['volume_uuid'] = volume
    notes = []
    if any(_same_place(other['root'], root) for other in links):
        notes.append('This path was previously linked to another folder; that link will be replaced with this folder.')
    answer = confirm(window_text(vault, state, candidate, notes))
    if answer == 'unavailable':
        raise KapiError('unavailable', 'Could not open confirmation dialog (agent sandbox, remote session, or tkinter missing). '
                        'Run in your own terminal:\n  ' + command_hint(vault, 'link', folder))
    if answer != 'yes':
        return {'status': 'declined', 'root': root, 'project': project}
    seen = sorted(other['id'] for other in links if _same_place(other['root'], root))

    def change(current):
        if not _same_identity(root, candidate, fs_id(root)):
            raise KapiError('changed', 'Folder changed while the dialog was open; nothing was saved. Try again.')
        here = sorted(other['id'] for other in current if _same_place(other['root'], root))
        kept = [other for other in current if not _same_place(other['root'], root)]
        # What the window replaced must still be what is there: another window may have linked this
        # folder meanwhile, and its grant must not be overwritten silently.
        if here != seen or any(_name_key(other['project']) == _name_key(project) or _covers(other['root'], root) or
                               _covers(root, other['root']) for other in kept):
            raise KapiError('changed', 'Registry changed while the dialog was open; nothing was saved. Try again.')
        entry = dict(candidate, linked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
        return kept + [entry], entry
    entry = _change_links(state, change, vault)
    return {'status': 'linked', 'root': entry['root'], 'project': entry['project'], 'summary': entry['summary']}


def unlink(state, target=None, vault=None):
    """Remove the Kapı grant that covers target (a folder inside a linked project, or the exact
    recorded path of a linked folder that no longer exists). No window: it only ever shares less.
    The result names which clients' global bridges were checked for other roots that still serve
    the folder; a client outside that check (Pi's own roots, another config folder) is not known."""
    raw = os.fspath(target) if target is not None else os.getcwd()
    folder = _real(raw)

    def change(current):
        chosen, _ = match(folder, current) if os.path.isdir(folder) else (None, 'none')
        if chosen is None:
            # Without the folder its identity cannot be checked: only the recorded spelling counts.
            spellings = {folder, os.path.abspath(raw)}
            chosen = next((other for other in current if other['root'] in spellings), None)
        if chosen is None:
            return current, None
        return [other for other in current if other is not chosen], chosen
    removed = _change_links(state, change, vault)
    still, checked = legacy_roots_covering(state, folder)
    result = {'status': 'unlinked' if removed else 'not_linked', 'folder': folder,
              'still_served_by': still, 'checked': checked}
    if removed:
        result.update(root=removed['root'], project=removed['project'])
    return result


def legacy_roots_covering(state, folder):
    """([(harness, root)], [checked harnesses]): --project-root folders of this vault's global
    bridges that cover folder, read only, from the client settings this environment names."""
    found, checked = [], []
    for harness in HARNESSES:
        info = _hook_info(harness, state)
        if info == 'unreadable':
            continue
        checked.append(harness)
        for root in (info or {}).get('roots', ()):
            if os.path.isdir(root) and _covers(_real(root), folder) and [harness, root] not in found:
                found.append([harness, root])
    return found, checked


def _hook_info(harness, state):
    """This state's bridge in one client's settings: None (none), 'unreadable', or its
    --project-root list and the bridge scripts its commands run."""
    import vesper.bridge as bridge
    try:
        if harness == 'opencode':
            _, settings = bridge._settings_snapshot(bridge.global_opencode_settings_path())
            commands = [settings.get('command')] if settings.get('managed_by') == bridge.OPENCODE_MANAGED else []
        else:
            _, settings = bridge._settings_snapshot(bridge.global_hook_path(harness))
            events = settings.get('vesper-bridge' if harness == 'antigravity' else 'hooks', {})
            commands = []
            for groups in events.values() if isinstance(events, dict) else ():
                for group in groups if isinstance(groups, list) else ():
                    handlers = group.get('hooks', [group]) if isinstance(group, dict) else ()
                    for handler in handlers if isinstance(handlers, list) else ():
                        if isinstance(handler, dict):
                            for field in ('command', 'commandWindows'):
                                command = handler.get(field)
                                if 'vesper_bridge.py' in bridge._decoded_command(command):
                                    commands.append(bridge.hook_arguments(command))
    except (OSError, ValueError):
        return 'unreadable'
    roots, scripts, mine = [], [], False
    for arguments in commands:
        if (not isinstance(arguments, list) or not all(isinstance(arg, str) for arg in arguments)
                or arguments.count('--state') != 1):
            continue
        index = arguments.index('--state') + 1
        try:
            if index >= len(arguments) or Path(arguments[index]).resolve() != Path(state).resolve():
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        mine = True
        roots.extend(arguments[i + 1] for i, value in enumerate(arguments[:-1]) if value == '--project-root')
        scripts.extend(value for value in arguments if value.replace('\\', '/').endswith('/vesper_bridge.py'))
    if not mine:
        return None
    return {'roots': list(dict.fromkeys(roots)), 'scripts': list(dict.fromkeys(scripts))}


def _runs_this_vault(info, vault):
    """Every command of this bridge runs this vault's installed bridge (one that reads Kapı links)."""
    expected = Path(_real(vault)) / '.claude' / 'scripts' / 'vesper_bridge.py'
    return bool(info['scripts']) and all(_same_place(_real(script), str(expected)) for script in info['scripts'])


def status(vault, state, target=None, everything=False):
    """Read only: this folder and which clients run the bridge for this vault; every link with its
    path only when asked (`durum --hepsi`, for the owner; the project-facing skill does not)."""
    import vesper.bridge as bridge
    record = _read_record(state)
    links, problem = _read_registry(state, vault)
    if _other_installed_vault(record.get('vault'), vault):
        links, problem = [], 'other_vault'
    folder = _real(target if target is not None else os.getcwd())
    rows = []
    for entry in links if everything else ():
        current = fs_id(entry['root'])
        rows.append(dict(entry, state='ok' if _same_identity(entry['root'], entry, current) else
                         ('missing' if not os.path.isdir(entry['root']) else 'changed')))
    here = {'folder': folder}
    if _vault_owned(Path(folder), Path(_real(vault))):
        here['state'] = 'vault'
    else:
        chosen, reason = match(folder, links)
        here['state'] = reason
        if chosen:
            here.update(root=chosen['root'], project=chosen['project'], summary=chosen['summary'])
        else:
            here['still_served_by'], here['checked'] = legacy_roots_covering(state, folder)
    clients = {}
    for harness in HARNESSES:
        try:
            owner = bridge.bridge_owner(harness, state)['state']
        except (OSError, ValueError):
            owner = 'unreadable'
        if owner == 'mine':
            profile = record.get('profiles', {}).get(harness)
            info = _hook_info(harness, state)
            if profile and str(bridge.global_hook_path(harness)) != profile:
                owner = 'other_profile'
            elif not isinstance(info, dict):
                owner = 'unreadable'
            elif not _runs_this_vault(info, vault):
                owner = 'other_script'  # e.g. installed from a source checkout: it never reads Kapı links
        clients[harness] = owner
    return {'status': 'ok' if not problem else problem, 'count': len(links), 'links': rows, 'here': here,
            'clients': clients, 'skills': sorted(record.get('skills', {})), 'delivery': 'unknown'}


# --- kapi kur / kaldir -------------------------------------------------------------------

def _config_home(harness):
    home = Path.home()
    if harness == 'claude':
        custom = os.environ.get('CLAUDE_CONFIG_DIR')
        return Path(custom) if custom else home / '.claude'
    if harness == 'codex':
        custom = os.environ.get('CODEX_HOME')
        return Path(custom) if custom else home / '.codex'
    if harness == 'antigravity':
        return home / '.gemini'
    return Path(os.environ.get('XDG_CONFIG_HOME') or (home / '.config')) / 'opencode'


def skill_path(harness):
    """Where each client reads user skills from (bodies load only when the skill is used)."""
    home = Path.home()
    if harness == 'claude':
        return _config_home('claude') / 'skills' / SKILL / 'SKILL.md'
    if harness == 'codex':
        return home / '.agents' / 'skills' / SKILL / 'SKILL.md'
    if harness == 'antigravity':
        return home / '.gemini' / 'config' / 'skills' / SKILL / 'SKILL.md'
    return _config_home('opencode') / 'skills' / SKILL / 'SKILL.md'


def skill_text(vault):
    """The description every session sees names no path; the body, read only when the person asks,
    carries this vault's command."""
    cli = command_hint(vault)
    shell_note = ' These commands are for PowerShell.' if os.name == 'nt' else ''
    return ('---\n'
            'name: ' + SKILL + '\n'
            'description: Use when the user wants to use Vesper memory in the current folder, '
            'link or unlink a project folder, list linked folders, or view the latest session summary '
            'for this project ("use my memory here", "link to vesper", "unlink from vesper").\n'
            '---\n' + SKILL_MARKER + '\n\n'
            '# Vesper: link this folder\n\n'
            'Run commands inside the user\'s current folder.' + shell_note + '\n\n'
            '- Link: `' + cli + ' link`\n'
            '  Opens a local confirmation dialog showing the folder and what will be shared. '
            'Wait for the user to approve; never click or bypass the dialog or edit the registry file directly. '
            'If a dialog cannot open, hand the printed command to the user to run in their terminal.\n'
            '- Latest summary for this project: `' + cli + ' gate context`\n'
            '  If none exists, say so; do not search other projects.\n'
            '- Folder status: `' + cli + ' status`\n'
            '- Unlink: `' + cli + ' unlink` (stops automatic injection)\n\n'
            'This skill only provides the vault command; it does not grant write permission. '
            'If the folder is unlinked, ask before writing notes or receipts to the vault. '
            'Asking for a summary in chat is not a request to save it. Write only when explicitly asked.\n\n'
            'Open a new session in this folder to receive the startup note. '
            'Vesper writes nothing into the project folder; do not create project files for this.\n')






def _write_record(state, record):
    _atomic_write(os.path.join(os.fspath(state), RECORD), dict(record, schema=SCHEMA))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def install(vault, state, harnesses=None):
    """Put the registry-reading bridge and the vesper-link skill into each chosen client.

    A client already running this vault's bridge keeps its hooks (it reads the registry too). A
    client owned by another vault, or with unclear ownership, is left alone. A skill file this
    command did not write is never replaced. Every file is recorded before it is written, so
    `gate remove` can remove an interrupted install."""
    import vesper.bridge as bridge
    vault, state = Path(_real(vault)), Path(state)
    chosen = list(dict.fromkeys(harnesses or [h for h in HARNESSES if _config_home(h).is_dir()]))
    if not chosen:
        raise KapiError('no_client', 'No supported client found (Claude Code, Codex, Antigravity). '
                        'Select one explicitly.')
    results = []
    with _Lock(state):
        owner_guard(vault, state)  # a copied vault must not take over the original's Kapı
        record = _read_record(state) or {'hooks': {}, 'profiles': {}, 'skills': {}}
        record['vault'] = str(vault)
        for harness in chosen:
            row = {'harness': harness}
            results.append(row)
            try:
                found = bridge.bridge_owner(harness, state)
                owner = found['state']
                if owner == 'mine' and _other_installed_vault(found.get('vault'), vault):
                    owner = 'other'  # this state's hooks, but they call another installed vault
            except (OSError, ValueError):
                owner = 'unreadable'
            here = str(bridge.global_hook_path(harness))
            if record['profiles'].get(harness, here) != here:
                # One client settings folder per client in this release (a second profile is refused).
                row['hooks'], row['file'] = 'other_profile', record['profiles'][harness]
                continue
            if owner == 'absent':
                if harness not in record['hooks']:
                    record['hooks'][harness] = here
                    _write_record(state, record)
                try:
                    bridge.install_bridge(vault, state, harness, [], kapi=True)
                except (OSError, ValueError) as exc:
                    row['hooks'], row['error'] = 'error', str(exc)[:200]
                    continue
                row['hooks'] = 'installed'
            elif owner == 'mine':
                info = _hook_info(harness, state)
                if info == 'unreadable' or info is None:
                    row['hooks'] = 'unreadable'
                    continue
                if harness in record['hooks'] and not info['roots']:
                    try:  # its own Kapı hooks are rewritten: a moved vault or another Python
                        bridge.install_bridge(vault, state, harness, [], kapi=True)
                    except (OSError, ValueError) as exc:
                        row['hooks'], row['error'] = 'error', str(exc)[:200]
                        continue
                elif not _runs_this_vault(info, vault):
                    # A bridge this state owns that runs another script (installed from a source
                    # checkout or an older layout) never reads Kapı links: no skill that would promise it.
                    row['hooks'] = 'other_script'
                    continue
                row['hooks'] = 'kept'
            else:
                row['hooks'] = owner  # other, unidentified, mixed or unreadable: nothing written
                continue
            record['profiles'][harness] = here
            path = skill_path(harness)
            text = skill_text(vault).encode('utf-8')
            key = str(path)
            try:
                current = path.read_bytes() if path.is_file() and not path.is_symlink() else None
            except OSError:
                current = None
            if (path.exists() or path.is_symlink()) and (current is None or record['skills'].get(key) != _sha(current)):
                row['skill'] = 'foreign'  # someone else's file at this path stays as it is
                continue
            if current == text:
                row['skill'] = 'kept'
                continue
            previous = record['skills'].get(key)
            record['skills'][key] = _sha(text)
            _write_record(state, record)
            try:
                _write_bytes(path, text)
            except OSError:
                # Atomic replacement failed. Retain the previous digest for a retry.
                if previous is None:
                    record['skills'].pop(key)
                else:
                    record['skills'][key] = previous
                _write_record(state, record)
                row['skill'] = 'error'
                continue
            row['skill'] = 'written'
        ready = sum(row.get('skill') in ('written', 'kept') for row in results)
        if any(row['hooks'] in ('installed', 'kept') for row in results):
            _write_record(state, record)
    status_ = 'installed' if ready == len(results) else ('partial' if ready else 'unavailable')
    return {'status': status_, 'clients': results}


def uninstall(state, vault=None):
    """Remove what `gate setup` wrote and this vault's links. A bridge that carries project roots of
    its own (installed with `bridge --install`) and a skill file edited since stay. An entry whose
    removal cannot be verified here (another config folder, unreadable settings) stays recorded."""
    import vesper.bridge as bridge
    results = {'hooks': [], 'skills': [], 'kept': []}
    with _Lock(state):
        if vault is not None:
            owner_guard(vault, state)
        record = _read_record(state)
        links, problem = _read_registry(state)
        if problem:
            raise KapiError(problem, 'Gate registry is unreadable or from a newer version: ' + str(Path(state) / REGISTRY))
        hooks = record.get('hooks', {})
        profiles = record.get('profiles', {})
        pending_hooks, pending_profiles, pending_skills = {}, {}, {}
        active_skills = {str(skill_path(h)): h for h in HARNESSES}
        for harness, written in profiles.items():
            if str(bridge.global_hook_path(harness)) != written:
                # kur ran with another CLAUDE_CONFIG_DIR / CODEX_HOME / XDG_CONFIG_HOME: never guess.
                results['kept'].append({'harness': harness, 'reason': 'other_config', 'file': written})
                pending_profiles[harness] = written
                active_skills.pop(str(skill_path(harness)), None)
                if harness in hooks:
                    pending_hooks[harness] = written
                continue
            if harness not in hooks:
                continue  # this profile used a pre-existing bridge
            info = _hook_info(harness, state)
            if info == 'unreadable':
                results['kept'].append({'harness': harness, 'reason': 'unreadable', 'file': written})
                pending_hooks[harness] = written
                continue
            if info is None:
                continue  # verified absent
            if info['roots']:
                results['kept'].append({'harness': harness, 'reason': 'project_roots'})
                continue
            bridge.uninstall_bridge(harness, state=state)
            results['hooks'].append(harness)
        for key, digest in record.get('skills', {}).items():
            if key not in active_skills:
                pending_skills[key] = digest
                results['kept'].append({'skill': key, 'reason': 'other_config', 'file': key})
                continue
            path = Path(key)
            try:
                if not stat.S_ISREG(path.lstat().st_mode):
                    continue
                if _sha(path.read_bytes()) != digest:
                    results['kept'].append({'skill': key, 'reason': 'edited'})
                    continue
                path.unlink()
                try:
                    path.parent.rmdir()  # only when nothing else is in the skill folder
                except OSError:
                    pass
                results['skills'].append(key)
            except FileNotFoundError:
                continue  # already gone
            except OSError:
                results['kept'].append({'skill': key, 'reason': 'unreadable'})
                pending_skills[key] = digest
                harness = active_skills[key]
                if harness in profiles:
                    pending_profiles[harness] = profiles[harness]
        registry = Path(state) / REGISTRY
        registry.unlink(missing_ok=True)
        retry_needed = bool(pending_profiles or pending_hooks or pending_skills)
        if retry_needed:
            _write_record(state, {'vault': record.get('vault'), 'hooks': pending_hooks,
                                  'profiles': pending_profiles, 'skills': pending_skills})
        elif (Path(state) / RECORD).is_file():
            (Path(state) / RECORD).unlink()
        results['links'] = len(links)
    return dict(results, status='partial' if retry_needed else 'uninstalled')


# --- CLI -----------------------------------------------------------------------------------

def _lines(command, result):
    status_ = result.get('status')
    if command in ('context', 'baglam'):
        detail = {'disabled': 'Session summary sharing is disabled for this link.',
                  'empty': 'No session summary available for this link.'}
        return ['Project: ' + result['project'], result['context'] or detail[status_]]
    if command in ('link', 'bagla'):
        if status_ == 'linked':
            return ['Linked: ' + result['root'], 'Project name in Vesper: ' + result['project'],
                    'Open a new session in this folder to activate Vesper. To undo: vesper.py unlink']
        if status_ == 'already':
            return ['Already linked (project: ' + result['project'] + ').']
        return ['Cancelled; nothing changed.']
    if command in ('unlink', 'ayir'):
        if status_ == 'unlinked':
            lines = ['Gate link removed: ' + result['root'] + ' (project: ' + result['project'] + '). '
                     'Records already written to Vesper remain intact.']
        else:
            lines = ['No gate link for this folder; nothing changed.']
        lines.extend(_coverage_lines(result))
        return lines
    if command in ('status', 'durum'):
        words = {'ok': 'present', 'missing': 'missing folder', 'changed': 'different folder at this path; re-link'}
        if result['links']:
            lines = ['Linked folders (' + str(len(result['links'])) + '):']
            lines += ['- ' + row['project'] + ': ' + row['root'] + ' (' + words[row['state']] + ')' for row in result['links']]
        else:
            lines = [str(result.get('count', 0)) + ' linked folder(s) on this machine (list all: vesper.py status --all).']
        here = result['here']
        lines.append({'linked': 'This folder: linked, project "' + str(here.get('project')) + '" (' + str(here.get('root')) + ').',
                      'vault': 'This folder: the Vesper vault itself.',
                      'stale': 'This folder: previously linked, but a different folder is now at this path; re-link or unlink.',
                      'nested_git': 'This folder: separate git repo inside a linked project; receives nothing.',
                      }.get(here['state'], 'This folder: not linked.'))
        if here.get('state') != 'linked':
            lines.extend(_coverage_lines(here))
        if here.get('state') == 'linked':
            lines.append('Project summary on this link: ' + ('yes.' if here.get('summary') else 'no.'))
        installed = [LABELS[h] for h, owner in result['clients'].items() if owner == 'mine']
        lines.append('Clients with bridge installed: ' + (', '.join(installed) if installed else 'none (vesper.py gate setup)'))
        others = [LABELS[h] for h, owner in result['clients'].items() if owner in ('other', 'unidentified', 'mixed')]
        if others:
            lines.append('Owned by another vault or unrecognized install: ' + ', '.join(others))
        stale = [LABELS[h] for h, owner in result['clients'].items() if owner == 'other_script']
        if stale:
            lines.append('Older bridge command not reading linked folders: ' + ', '.join(stale) +
                         ' (reinstall with bridge --install from this vault).')
        lines.append('Gate supports Claude Code, Codex, and Antigravity; a second client profile is not supported.')
        lines.append('Delivery: Gate cannot confirm the client forwarded text to the model. In a new session, '
                     'seeing "Vesper bridge active" confirms it is running.')
        if result['status'] in ('too_new', 'unreadable'):
            lines.append('Gate registry is unreadable or from a newer version.')
        if result['status'] == 'other_vault':
            lines.append('Gate registry belongs to another vault. Install this copy with its own state folder.')
        return lines
    if command in ('setup', 'kur'):
        words = {'installed': 'hooks installed', 'kept': 'hooks already belong to this vault',
                 'other': 'another vault\'s bridge is installed, untouched', 'unidentified': 'unrecognized bridge, untouched',
                 'mixed': 'mixed bridge config, untouched', 'unreadable': 'settings file unreadable, untouched',
                 'error': 'could not write hooks, settings preserved',
                 'other_profile': 'Gate is installed for another profile of this client; second profile unsupported',
                 'other_script': 'older bridge command for this vault does not read linked folders; '
                                 'reinstall with vesper.py bridge --install first'}
        skills = {'written': 'skill written', 'kept': 'skill up to date', 'foreign': 'another skill exists here, untouched',
                  'error': 'could not write skill, retry setup'}
        lines = ['Gate setup result:']
        for row in result['clients']:
            lines.append('- ' + LABELS[row['harness']] + ': ' + words.get(row['hooks'], row['hooks']) +
                         ('; ' + skills[row['skill']] if row.get('skill') else ''))
            if row['hooks'] == 'error' and 'different owner' in str(row.get('error', '')):
                lines.append('  Reason: settings file is owned by a different user. '
                             'Fix ownership and retry: icacls "<file>" /setowner <user>')
        if any(row['harness'] == 'codex' and row['hooks'] == 'installed' for row in result['clients']):
            lines.append('Codex: ensure hooks feature is enabled; approve new hooks via /hooks.')
        if any(row.get('skill') in ('written', 'kept') for row in result['clients']):
            lines.append('Restart clients where the skill was installed. In a project folder, say "use my memory here".')
        return lines
    if command in ('remove', 'kaldir'):
        heading = 'Gate partially removed: ' if result['status'] == 'partial' else 'Gate removed: '
        lines = [heading + str(len(result['hooks'])) + ' client hook(s), ' +
                 str(len(result['skills'])) + ' skill file(s), ' + str(result['links']) + ' linked folder(s).']
        for row in result['kept']:
            lines.append('Kept: ' + (LABELS.get(row.get('harness'), '') or row.get('skill', '')) + ' (' +
                         {'project_roots': 'bridge installed with explicit project roots; remove via vesper.py bridge --uninstall',
                          'edited': 'edited by user', 'unreadable': 'unreadable, kept in record',
                          'other_config': 'installed under another config folder (' + str(row.get('file')) +
                                          '); re-run with the same CLAUDE_CONFIG_DIR / CODEX_HOME / XDG_CONFIG_HOME'
                          }[row['reason']] + ')')
        return lines
    return [json.dumps(result, ensure_ascii=False)]


def _coverage_lines(result):
    """What still serves the folder, and how far that is known: only the named clients' global
    settings in this environment were read."""
    lines = []
    for harness, root in result.get('still_served_by') or ():
        lines.append('Note: ' + LABELS[harness] + ' bridge covers this folder via explicit project root (' + root +
                     '); Vesper stays active there. To remove: vesper.py bridge --harness ' + harness +
                     ' --uninstall')
    checked = [LABELS[h] for h in result.get('checked') or ()]
    if checked:
        lines.append('Checked global bridges: ' + ', '.join(checked) + '. Pi roots and other config '
                     'directories were not checked. Manual Vesper CLI lookup remains available.')
    return lines


def _print(text, stream):
    try:
        print(text, file=stream)
    except UnicodeEncodeError:  # a legacy console code page: keep the line, lose the letters
        encoding = getattr(stream, 'encoding', None) or 'ascii'
        print(text.encode(encoding, 'replace').decode(encoding), file=stream)


def main(argv, vault, state, as_json=False):
    parser = argparse.ArgumentParser(prog='vesper.py', description='Gate: link a project folder to Vesper')
    sub = parser.add_subparsers(dest='command', required=True)
    add = sub.add_parser('link', aliases=['bagla'], help='Link this folder (or its enclosing git repo) with confirmation')
    add.add_argument('folder', nargs='?', help='Folder to link (default: current directory)')
    add.add_argument('--name', '--ad', dest='name', help='Project name in Vesper (default: folder name)')
    remove = sub.add_parser('unlink', aliases=['ayir'], help='Remove the link for this folder')
    remove.add_argument('folder', nargs='?')
    show = sub.add_parser('status', aliases=['durum'], help='Show status for this folder and clients; --all lists all links')
    show.add_argument('folder', nargs='?')
    show.add_argument('--all', '--hepsi', dest='all', action='store_true', help='List all linked folders with paths')
    gate_cmd = sub.add_parser('gate', aliases=['kapi'], help='Gate setup: setup, remove, or context')
    actions = gate_cmd.add_subparsers(dest='action', required=True)
    context = actions.add_parser('context', aliases=['baglam'], help='Show approved latest project summary for a folder')
    context.add_argument('folder', nargs='?', help='Project or subfolder (default: current directory)')
    setup = actions.add_parser('setup', aliases=['kur'], help='Install bridge hooks and vesper-link skill in clients')
    setup.add_argument('--client', '--istemci', dest='client', action='append', choices=HARNESSES,
                       help='Only this client (repeatable)')
    teardown = actions.add_parser('remove', aliases=['kaldir'], help='Remove hooks, skills, and links created by setup')
    for each in (add, remove, show, context, setup, teardown):
        each.add_argument('--json', action='store_true', help=argparse.SUPPRESS)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    as_json = as_json or args.json
    raw_cmd = args.action if args.command in ('gate', 'kapi') else args.command
    command = {
        'bagla': 'link', 'ayir': 'unlink', 'durum': 'status',
        'baglam': 'context', 'kur': 'setup', 'kaldir': 'remove',
    }.get(raw_cmd, raw_cmd)
    try:
        if command == 'link':
            result = link(vault, state, args.folder, args.name)
        elif command == 'unlink':
            result = unlink(state, args.folder, vault)
        elif command == 'status':
            result = status(vault, state, args.folder, args.all)
        elif command == 'context':
            result = folder_context(vault, state, args.folder)
        elif command == 'setup':
            result = install(vault, state, args.client)
        else:
            result = uninstall(state, vault)
    except KapiError as exc:
        if as_json:
            print(json.dumps({'error': exc.code, 'message': str(exc)}, ensure_ascii=True), file=sys.stderr)
        else:
            _print(str(exc), sys.stderr)
        return 1
    if as_json:
        print(json.dumps(result, ensure_ascii=True, indent=2))
    else:
        _print('\n'.join(_lines(command, result)), sys.stdout)
    return 1 if result.get('status') in ('declined', 'partial', 'unavailable') else 0
