"""SQLite write-log connection, session key derivation, and authorization checks (Layer 5)."""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat

LOG_DATABASE = 'writes.sqlite3'


_SHA256 = re.compile(r'[0-9a-f]{64}')


LOG_BUSY_TIMEOUT = 0.5


def log_path(state, generation):
    """Resolve the log chosen when this index was created; only an index ID may enter the filename."""
    if generation is None:
        return Path(state) / LOG_DATABASE
    if not isinstance(generation, str) or not re.fullmatch(r'[0-9a-f]{32}', generation):
        raise ValueError('invalid write log generation')
    return Path(state) / ('writes-' + generation + '.sqlite3')


@contextmanager
def connect_log(store, *, write=False, timeout=LOG_BUSY_TIMEOUT):
    """A connection to the write log of `store`, or None when there is none yet and `write` is False.

    A writer creates the file (0600) on first use. A reader opens it read-only, so it never
    creates the file, its schema or a journal. The log belongs to the index identity and its
    current vault root. Reinstalling at the same path or forking the index elsewhere cannot
    adopt another vault’s observations."""
    path = log_path(store.state_dir, store.write_log_generation)
    with connect_bound_database(store, path, write, timeout) as db:
        yield db


@contextmanager
def connect_bound_database(store, path, write, timeout=LOG_BUSY_TIMEOUT):
    """Bind a dedicated local SQLite file to this index and vault."""
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('write log must be a regular file')
    if not path.exists():
        if not write:
            yield None
            return
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    from vesper.fastpath import sqlite_file_uri
    uri = sqlite_file_uri(path, 'mode=rw' if write else 'mode=ro')
    with closing(sqlite3.connect(uri, uri=True, timeout=timeout)) as db:
        if not write:
            db.execute('PRAGMA query_only=ON')
        with db:
            if write:
                db.execute('BEGIN IMMEDIATE')  # first writers must not race the binding check
            # The index already proved its recorded spelling names this vault (one folder may
            # answer to several spellings); a log carries that same text, so it binds to it.
            root = str(store.vault_root)
            _bind(db, store.index_id, getattr(store, 'vault_binding', None) or root, write, root)
            yield db


def _bind(db, index_id, root, write, spelling=None):
    if not isinstance(index_id, str) or not re.fullmatch(r'[0-9a-f]{32}', index_id):
        raise ValueError('index has no write log identity')
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    binding = dict(db.execute('SELECT key, value FROM log_binding')) if 'log_binding' in tables else {}
    if tables:
        if binding.get('index_id') != index_id or binding.get('vault_root') not in (root, spelling or root):
            raise ValueError('write log does not belong to this index and vault')
    elif write:
        db.execute('CREATE TABLE log_binding(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.executemany('INSERT INTO log_binding VALUES (?, ?)', [('index_id', index_id), ('vault_root', root)])


def source_key(source):
    return hashlib.sha256(source.encode('utf-8')).hexdigest()[:24]


def scoped_session(raw, vault=None, cwd=None, *, state=None, harness=None):
    """Use the bridge grant for linked projects, the cwd for legacy roots, and the raw ID in the vault."""
    if vault is None:
        return raw
    cwd = Path(cwd or Path.cwd()).resolve()
    if cwd.is_relative_to(Path(vault).resolve()):
        return raw
    scope = str(cwd)
    if state is not None:
        from vesper.gate_links import HARNESSES, linked_root, read_links
        if harness is None:
            harness = ('antigravity' if os.environ.get('ANTIGRAVITY_CONVERSATION_ID') == raw
                       else 'codex' if os.environ.get('CODEX_THREAD_ID') == raw
                       else 'claude')
        if harness in HARNESSES:
            link = linked_root([cwd], vault, read_links(state, vault, harness))
            if link:
                scope = link['id']
            elif harness != 'antigravity':
                # A subfolder of one verified git --project-root is that project (Claude Code carries `cd`).
                from vesper.bridge_paths import bridge_roots, repo_root
                owner = repo_root(cwd, bridge_roots(harness, state, vault))
                if owner is not None:
                    scope = str(owner)
    return json.dumps([scope, raw])


def session_key(raw, vault=None, cwd=None, *, state=None, harness=None):
    session = scoped_session(raw, vault, cwd, state=state, harness=harness)
    return hashlib.sha256(session.encode('utf-8')).hexdigest()[:24]


def inside(vault, source):
    """The regular file at `source` with no symlink on its way down from the vault, or None."""
    root = Path(vault).resolve()
    path = root
    for part in PurePosixPath(source).parts:
        path = path / part
        if path.is_symlink():
            return None
    return path if path.is_file() and path.resolve().is_relative_to(root) else None


def _sha(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path else None
    except OSError:
        return None


def authorized(store, vault, keys, audience):
    """{source key: (path, record, current sha256, revisions)} for the keys whose source the audience may see.

    `revisions` holds the byte hashes of the note's own retained revisions. A row is about this
    note only when its written bytes are one of them: a path that another note used before, or
    bytes the index never held for this note, are not this note's history.

    No index transaction stays open while history() verifies sources or files are hashed, so a
    slow disk under this reader never blocks a note write. After hashing the current file,
    compare the immutable event sequences. New, hidden or expired events leave the note out.
    """
    from vesper.core_text import _rejected_inference, sensitive_source
    with store._connect() as db:
        index = {source_key(source): (source, rid) for source, rid in db.execute('SELECT source, id FROM markdown_sources')}
    found = {}
    for key in keys:
        if key not in index:
            continue
        source, rid = index[key]
        if sensitive_source(source):
            continue
        visible = store.history(rid, audience)
        if not visible:
            continue
        if not all(isinstance(event, dict) and isinstance(event.get('record'), dict) for event in visible):
            continue
        revisions = {event['record'].get('source_sha256') for event in visible}
        record = visible[-1]['record']
        digest = record.get('source_sha256') if isinstance(record, dict) else None
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest) or _rejected_inference(record):
            continue
        current = _sha(inside(vault, source))
        if current != digest:
            continue
        with store._connect() as db:
            retained = db.execute('SELECT sequence FROM events WHERE record_id=? ORDER BY sequence', (rid,)).fetchall()
        if [event.get('sequence') for event in visible] != [seq for (seq,) in retained]:
            continue
        found[key] = (source, record, current, revisions)
    return found

