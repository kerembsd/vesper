"""Cooperative, byte-preserving writes of human Markdown sources (stdlib only).

The persistent OS lock is vault-local: an MSIX AppData redirect can split even a
pinned state path between clients. Uncooperative editors do not take this lock.
"""
from collections import Counter
from contextlib import contextmanager, ExitStack
import hashlib
import base64
import errno
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time
import unicodedata
import uuid
from vesper.note_fs import LOCAL_DIRECTORY, _HELD_LOCKS, NoteConflict, Utf8InputError, _SURROGATE, _encoded_surrogate, _pair, _byte_problem, utf8_problem, decode_utf8, require_utf8_text, require_utf8_values, _unlinked, MAX_NAME_BYTES, MAX_SOURCE_BYTES, _RESERVED_CHARACTERS, validate_source_name, _source_name, _portable_name, _windows_device, _checked_source, source_path, _fsync_parent, locked, vault_locked

# The retry journal is local and bounded. Pruning only forgets a replay answer: a late
# retry then meets the ordinary expected-hash or source-exists check and cannot write twice.
IDEMPOTENCY_MAX_RECORDS = 256
IDEMPOTENCY_MAX_AGE = 7 * 24 * 3600
_IDEMPOTENCY_KEY = re.compile(r'[A-Za-z0-9_-]{1,128}')
_IDEMPOTENCY_RECORD = re.compile(r'[0-9a-f]{64}\.json')
_IDEMPOTENCY_TEMPORARY = re.compile(r'\.idempotency-[^/\\]*\.tmp')




class NotePartialWrite(NoteConflict):
    """Replacement completed; the caller must not assume the source is unchanged."""
    def __init__(self, details, cause):
        super().__init__('source written but verification failed after replace (' +
                         type(cause).__name__ + '); reread source and run sync before retrying')
        self.write_occurred = True
        self.details = dict(details, write_occurred=True, cause=type(cause).__name__)




















def _require_request_text(request):
    require_utf8_text(request.get('content'), 'content')
    require_utf8_text(request.get('text'), 'text')
    # Evidence paths are hashed into the retry identity and checked as vault paths (#443).
    require_utf8_values(request.get('evidence_refs'), 'evidence_refs')
    edits = request.get('edits')
    if isinstance(edits, list):
        for index, edit in enumerate(edits):
            if isinstance(edit, dict):
                for key in ('old', 'new'):
                    require_utf8_text(edit.get(key), 'edits[%d].%s' % (index, key), allow_nul=(key == 'old'))




# A new note or task name must be one that Windows, macOS and Linux can all store, so the vault
# stays movable between them. 255 UTF-8 bytes is the smallest common per-name limit (ext4);
# the whole source stays under half of macOS' 1024-byte path limit, leaving room for the vault
# folder. Windows' 260-character path limit still depends on where the vault lives.










def refuse_unicode_alias(root, source):
    """Refuse a new source when a folder or file on its path already exists in another Unicode form.

    macOS treats NFC and NFD spellings as one name, Linux and Windows as two. A second
    spelling beside the first cannot move between them, and on macOS the write lands under
    a spelling the index readback does not know. Checked before anything is written.
    """
    cursor, parts = Path(root), source.split('/')
    for index, part in enumerate(parts):
        try:
            with os.scandir(cursor) as entries:
                names = [entry.name for entry in entries]
        except OSError:
            return  # nothing below exists yet; the writer reports any other failure itself
        if part in names:
            cursor = cursor / part
            continue
        key = unicodedata.normalize('NFC', part)
        existing = next((name for name in names if unicodedata.normalize('NFC', name) == key), None)
        if existing is not None:
            raise ValueError('%r already exists in another Unicode form (NFC/NFD) of the same name; '
                             'use the existing spelling' % '/'.join(parts[:index] + [existing]))
        return








def _human(text):
    from vesper.frontmatter import parse
    metadata, _ = parse(text)
    if (str(metadata.get('kind', '')).casefold() in ('task', 'receipt', 'receipt-index')
            or metadata.get('generated')):
        raise ValueError('managed source; use the dedicated Vesper command')


def _refuse_tracked_view(engine, source):
    # A generated flat daily can lose its frontmatter during an external edit.
    # Current ownership rows still make it a managed view. Use the canonical
    # source, not a filename pattern or historical provenance of a retired view.
    with engine.store._connect() as db:
        # #411 keeps flat ownership outside the table understood by older engines.
        # Check both schemas so either PR can be installed independently.
        for table in ('receipt_views', 'receipt_flat_views'):
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if not exists:
                continue
            # The view keeps its own spelling: on a case-insensitive volume the folder can be Daily.
            for view, in db.execute(f'SELECT path FROM {table} WHERE path=? COLLATE NOCASE', (source,)):
                if view == source or _same_file(engine.root / view, engine.root / source):
                    raise ValueError('managed source; use the dedicated Vesper command')


def _same_file(first, second):
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False  # one of the names does not exist, so they are not one file


def _bytes(path):
    """A note's bytes, or None when it is missing.

    Only a regular file is read. A named pipe, socket or device named like a note would
    block or never end while the caller holds the vault-wide writer lock.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('source is not a regular file')
    flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) |
             getattr(os, 'O_NONBLOCK', 0))
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError('symlink or junction path rejected') from None
        raise
    with os.fdopen(fd, 'rb') as handle:
        # Recheck the opened file: the entry can be swapped after lstat.
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError('source is not a regular file')
        return handle.read()






def _enter_read_lock(stack, engine):
    """Reading waits for a running writer but needs no right to write (#1679).

    A read-only sandbox refuses to create the lock or open it for writing; the existing lock is
    then held shared. Where it cannot be opened at all the note is read without it, and False is
    returned: a writer publishes whole files only and note-edit compares the SHA-256 again.
    """
    try:
        stack.enter_context(locked(engine))
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EACCES, errno.EROFS):
            raise
        try:
            stack.enter_context(vault_locked(engine.root, shared=True))
        except (FileNotFoundError, PermissionError):
            return False
    return True


def read(engine, source):
    from vesper.util import _hash
    source_path(engine, source)
    with ExitStack() as stack:
        waited = _enter_read_lock(stack, engine)
        path = source_path(engine, source)
        source = path.relative_to(engine.root).as_posix()
        _refuse_tracked_view(engine, source)
        raw = _bytes(path)
        if raw == b'' and not waited:
            time.sleep(0.2)  # Without hard links a new note's name is reserved empty for a moment.
            raw = _bytes(path)
        text = decode_utf8(raw) if raw is not None else None
        if text is not None:
            _human(text)
    # A missing note reads as nulls so the caller can create it; `exists` says so
    # without a null check (#587).
    return {'source': source, 'exists': raw is not None,
            'sha256': _hash(raw) if raw is not None else None, 'content': text}


def _screen_note_edit_secrets(engine, text):
    """Reject secrets in raw text and decoded frontmatter (including duplicate JSON keys & escapes)."""
    if engine._protect(text)[1]:
        raise ValueError('secret_filter rejected note-edit content; remove secrets before retrying')
    body_text = text[1:] if text.startswith('\ufeff') else text
    lines = body_text.splitlines(keepends=True)
    if not lines or lines[0].strip() != '---':
        return
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        return
    header = ''.join(lines[1:end]).strip()
    if not header:
        return
    if header.startswith('{'):
        all_pairs = []

        def _capture_all(pairs):
            all_pairs.extend(pairs)
            return dict(pairs)

        try:
            json.loads(header, object_pairs_hook=_capture_all)
        except (ValueError, RecursionError):
            return  # Invalid JSON is rejected by _validate_candidate_markdown.
        for k, v in all_pairs:
            _protected, count = engine._protect_metadata({k: v})
            if count:
                raise ValueError('secret_filter rejected note-edit content; remove secrets before retrying')
        return
    from vesper import frontmatter as _fm
    try:
        meta, _body, _pw, _ = _fm._parse_frontmatter(body_text)
    except (ValueError, RecursionError):
        return
    if isinstance(meta, dict) and meta:
        _protected, count = engine._protect_metadata(meta)
        if count:
            raise ValueError('secret_filter rejected note-edit content; remove secrets before retrying')


def apply(engine, request, *, finalize=None, preserve_timestamps=False, runtime_card=False):
    committed = {}
    try:
        return _apply(engine, request, committed, finalize, preserve_timestamps=preserve_timestamps, runtime_card=runtime_card)
    except Exception as exc:
        # Includes cleanup, path checks, directory fsync, sync, DB readback,
        # diagnostics and lock release. Every exception after replace is explicit.
        if committed:
            raise NotePartialWrite(committed, exc) from exc
        raise


def check_idempotency_key(key):
    if key is None:
        return None
    if not isinstance(key, str) or not _IDEMPOTENCY_KEY.fullmatch(key):
        raise ValueError('idempotency_key must be 1-128 ASCII letters, digits, _ or -')
    return key


def evidence_refs(engine, refs, own_source=None, existing=True):
    """Note evidence follows the task contract: existing vault sources, stored as POSIX paths.

    Free-form session or candidate ids are not sources; cite the session's receipt
    source instead. Note metadata is delivered with the note, so a source under a
    sensitive folder is rejected rather than named. existing=False only canonicalizes,
    which lets a retry be matched before its evidence is checked again.
    """
    if refs is None:
        return []
    if not isinstance(refs, list) or not all(isinstance(ref, str) and ref.strip() for ref in refs):
        raise ValueError('evidence_refs must be a list of source paths')
    from vesper.core_text import sensitive_source
    own = None
    if existing and own_source is not None:
        own = engine._source_identity(engine._path(own_source))
    canonical, seen = [], set()
    for ref in refs:
        try:
            path = engine._path(ref, existing=existing)
        except ValueError:
            raise ValueError('evidence ref must be an existing vault source') from None
        relative = path.relative_to(engine.root).as_posix()
        if sensitive_source(relative):
            raise ValueError('evidence ref is under a sensitive directory excluded from the memory index')
        if existing:
            identity = engine._source_identity(path)
            if identity in seen:
                raise ValueError('evidence_refs must not repeat a source')
            if own is not None and identity == own:
                raise ValueError('evidence ref cannot be the note source itself')
            seen.add(identity)
        canonical.append(relative)
    return canonical


def _index_excluded(engine, source):
    from vesper.index import exclusions as index_exclusions, path_excluded, root_keys
    if not engine.state:
        return False
    excluded_keys, report = index_exclusions(engine.state, engine.root)
    return path_excluded(source, excluded_keys, root_keys(report))


def _idempotency_path(folder, key):
    directory = folder / 'idempotency'
    _unlinked(directory)
    directory.mkdir(exist_ok=True, mode=0o700)
    _unlinked(directory)
    # Case-insensitive volumes would merge keys that differ only in case; a digest keeps
    # every key distinct and keeps caller text out of file names.
    path = directory / (hashlib.sha256(key.encode('ascii')).hexdigest() + '.json')
    _unlinked(path)
    return path


def _request_digest(request):
    return hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def _save_idempotency(path, details, fingerprint):
    from vesper.util import _safe_replace
    _unlinked(path.parent)
    _unlinked(path)
    fd, temporary = tempfile.mkstemp(prefix='.idempotency-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(dict(details, request_sha256=fingerprint), out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        _unlinked(path.parent)
        _unlinked(path)
        _safe_replace(temporary, path)
        _fsync_parent(path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _prune_idempotency(directory, keep, now=None):
    """Keep at most IDEMPOTENCY_MAX_RECORDS recent records; the caller holds the writer lock."""
    now = time.time() if now is None else now
    records = []
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        record = _IDEMPOTENCY_RECORD.fullmatch(name)
        if not record and not _IDEMPOTENCY_TEMPORARY.fullmatch(name):
            continue
        try:
            info = os.lstat(directory / name)
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
            continue
        if not record:
            # Only lock holders write here, so a temporary left now is from a crash.
            _discard(directory / name)
        elif name != keep.name:
            records.append((info.st_mtime, name))
    records.sort(reverse=True)
    for position, (modified, name) in enumerate(records):
        if position >= IDEMPOTENCY_MAX_RECORDS - 1 or now - modified > IDEMPOTENCY_MAX_AGE:
            _discard(directory / name)


def _discard(path):
    try:
        os.unlink(path)
    except OSError:
        pass  # Pruning is best effort; it never fails the write it follows.


def _journal_idempotency(path, details, fingerprint, state):
    """'pending' is written before the source changes; 'committed' after it is verified."""
    _save_idempotency(path, dict(details, state=state), fingerprint)
    _prune_idempotency(path.parent, path)


def _seal_idempotency(path, details, fingerprint, output):
    # The source write is already verified, so a journal failure here must not turn it
    # into a conflict. The record stays pending, which still replays matching bytes.
    try:
        _save_idempotency(path, dict(details, state='committed'), fingerprint)
    except (OSError, ValueError):
        output['idempotency_journal'] = 'pending'
    return output


def _finalize_write(finalize, details, path, fingerprint):
    if finalize is None:
        return

    def checkpoint(written):
        # Only a verified write to this operation's source can advance its hash.
        # An interruption after cell refresh can then resume from pending bytes.
        if written['source'] == details['source']:
            details['sha256'] = written['sha256']
            if path:
                _journal_idempotency(path, details, fingerprint, 'pending')

    finalize(details, checkpoint)


def _replay_idempotency(engine, path, source, fingerprint, source_path, refs=(), finalize=None):
    """Answer a retry from the journal, or None when the keyed request never replaced the source."""
    from vesper.util import _hash
    _unlinked(path)
    raw = _bytes(path)
    if raw is None:
        return None
    try:
        saved = json.loads(raw.decode('utf-8'))
    except ValueError:
        saved = None
    if (not isinstance(saved, dict) or saved.get('state') not in ('pending', 'committed') or
            not isinstance(saved.get('sha256'), str)):
        raise ValueError('idempotency record unreadable; use a new idempotency_key')
    if saved.get('source') != source:
        raise ValueError('idempotency_key already used for a different source')
    if saved.get('request_sha256') != fingerprint:
        raise ValueError('idempotency_key already used for a different request')
    current = _bytes(source_path)
    if current is None or _hash(current) != saved['sha256']:
        if saved['state'] == 'pending':
            return None  # Interrupted before replacement: the ordinary checks decide.
        # A completed request is never applied again, even if the source was reverted.
        raise NoteConflict('idempotency_key request already completed and the source changed since; '
                           'note-read again')
    answer = {k: v for k, v in saved.items() if k not in ('request_sha256', 'state')}
    if saved.get('status') == 'unchanged':
        # The original answer wrote nothing and verified no projection; neither does its replay.
        return dict(answer, **({'evidence_refs': list(refs)} if refs else {}), idempotent=True)
    # Recover a write interrupted after source replacement but before final publication.
    result = engine.sync()
    if _index_excluded(engine, source):
        if _bytes(source_path) != current:
            raise NoteConflict('idempotent source requires projection review')
    else:
        with engine.store._connect() as db:
            row = db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id '
                             'WHERE m.source=?', (source,)).fetchone()
        if (engine._source_issues(result, source) or _bytes(source_path) != current or not row or
                json.loads(row[0]).get('source_sha256') != saved['sha256']):
            raise NoteConflict('idempotent source requires projection review')
    _finalize_write(finalize, answer, path, fingerprint)
    if saved['state'] != 'committed' or answer['sha256'] != saved['sha256']:
        _seal_idempotency(path, answer, fingerprint, answer)
    if refs:
        answer['evidence_refs'] = list(refs)
    answer['idempotent'] = True
    return answer


# A line break in an edit anchor: a whole CRLF pair or a bare LF, never the LF half of a pair.
_ANCHOR_LINE_BREAK = r'(?:\r\n|(?<!\r)\n)'
_RULE_CHANGE_CONTEXT_BUDGET = 2 * 1024 * 1024


def _anchor_matches(text, old, crlf):
    """(start, end) of every occurrence of old in text, overlapping ones included.

    crlf says whether the note had CRLF endings before the request, decided once per request,
    so an edit that brings a CRLF into an LF note cannot change how later edits match. A note
    without CRLF keeps the exact byte search of 3.18.0. In a note with CRLF endings a line break
    in old matches either ending, so an agent's LF anchor finds CRLF and mixed lines, and every
    spelling counts towards 'exactly once' instead of the first one found winning (#951).
    """
    if old == text:
        # The whole note, the shape internal writers send, occurs once at 0 in either mode;
        # the lookahead scan below would grow with the square of a long repetitive note.
        return [(0, len(text))]
    if not crlf or '\n' not in old:
        found, start = [], text.find(old)
        while start >= 0:
            found.append((start, start + len(old)))
            start = text.find(old, start + 1)
        return found
    pattern = _ANCHOR_LINE_BREAK.join(re.escape(piece) for piece in re.split(r'\r?\n', old))
    return [(match.start(), match.start() + len(match.group(1)))
            for match in re.finditer('(?=(%s))' % pattern, text)]


def _replace_anchor(text, start, end, new, crlf):
    # A whole-note replacement states its exact bytes. Only partial edits inherit CRLF.
    if crlf and (start, end) != (0, len(text)):
        new = new.replace('\r\n', '\n').replace('\n', '\r\n')
    return text[:start] + new + text[end:]


def _rule_lines(text, *, body_only=False):
    from vesper.companion_meta import FENCE, RULE
    from vesper.frontmatter import parse
    if not body_only:
        _, text = parse(text.removeprefix('\ufeff'))
    fence = None
    for line in text.splitlines():
        marker = FENCE.match(line)
        if marker:
            delimiter = marker.group(1)
            if fence is None:
                fence = delimiter
            elif delimiter.startswith(fence):
                fence = None
        elif fence is None and len(line) <= 1000 and RULE.match(line):
            yield line.strip()


def _replaced_rules(original, edits, removed, added, *, in_context=False):
    """(old line, new line) pairs that one targeted edit replaced: the old line is in that edit's
    matched lines and leaves the file, the new line is in what the same edit wrote.

    The response verifies unambiguous pairs against each edit's Markdown context.
    Repeat counts retain their original matching rules.
    """
    crlf = '\r\n' in original
    text = original
    context_budget = _RULE_CHANGE_CONTEXT_BUDGET
    pairs = set()
    for edit in edits or ():
        old, new = (edit.get('old'), edit.get('new')) if isinstance(edit, dict) else (None, None)
        if not isinstance(old, str) or not old or not isinstance(new, str):
            continue
        matches = _anchor_matches(text, old, crlf)
        if len(matches) != 1:
            continue
        start, end = matches[0]
        first = text.rfind('\n', 0, start) + 1
        last = text.find('\n', end)
        last = len(text) if last < 0 else last
        before_text = text[first:last]
        after_text = text[first:start] + new + text[end:last]
        if first == 0:
            before_text = before_text.removeprefix('\ufeff')
            after_text = after_text.removeprefix('\ufeff')
        before = {line.strip() for line in before_text.splitlines()}
        after = {line.strip() for line in after_text.splitlines()}
        gone, written = (before - after) & removed, (after - before) & added
        if in_context:
            if new == old:
                continue
            previous, text = text, _replace_anchor(text, start, end, new, crlf)
            if not gone or not written:
                continue
            # Confirm the candidates as rules in context. A fenced copy can share their text.
            prefix = previous[:first].removeprefix('\ufeff')
            needs_prefix = prefix.lstrip().startswith('---') or any(
                marker in prefix for marker in ('```', '~~~', '<<<<<<<'))
            scope_start = 0 if needs_prefix else first
            before_scope = previous[scope_start:last]
            after_end = last + len(text) - len(previous)
            after_scope = text[scope_start:after_end]
            context_budget -= len(before_scope) + len(after_scope)
            if context_budget < 0:
                return set()  # Bound optional parsing under the writer lock.
            try:
                before_counts = Counter(_rule_lines(before_scope, body_only=bool(scope_start)))
                after_counts = Counter(_rule_lines(after_scope, body_only=bool(scope_start)))
            except ValueError:
                continue  # An intermediate edit may temporarily leave invalid frontmatter.
            gone = {line for line in gone if after_counts[line] < before_counts[line]}
            written = {line for line in written if after_counts[line] > before_counts[line]}
            if len(gone) != 1 or len(written) != 1:
                continue  # A block replacement does not establish individual pairs.
        pairs.update((old_line, new_line) for old_line in gone for new_line in written)
    return pairs


def _rule_change(original, updated, edits):
    """Unambiguous rule replacements in Rules.md, as {'old', 'new'}, in file order.

    Only informs: whether the new wording reverses the old one is not decided here, and nothing
    is rejected. Pairs come from the same edit and do not depend on similarity.
    """
    old = Counter(_rule_lines(original))
    new = Counter(_rule_lines(updated))
    added = new - old
    if len(old) > 1000 or sum(added.values()) > 20:
        return None  # the same bound as the repeat diagnostics
    removed = {line for line in old if not new[line]}
    if not removed or not added:
        return None
    pairs = _replaced_rules(original, edits, removed, set(added), in_context=True)
    old_order = {line: index for index, line in enumerate(old)}
    new_order = {line: index for index, line in enumerate(new)}
    ordered = sorted(pairs, key=lambda pair: (old_order[pair[0]], new_order[pair[1]]))
    return [{'old': gone, 'new': line} for gone, line in ordered] or None


def _similar_rule(engine, source, original, updated, edits=None):
    """Repeat counts for Rules.md and a hint about one newly added rule.

    Word overlap cannot tell a repeat, a reversal and an independent rule apart, so similarity
    is only a hint and changes no count. A count grows only for an exact repeat of a rule line,
    and moves to a new wording only when one edit replaced the old line with it.
    """
    from vesper.core_text import _tokens
    from vesper.companion_meta import rule_scopes, SCOPE_TAG
    from vesper.writelog_db import connect_log, source_key
    old = Counter(_rule_lines(original))
    new = Counter(_rule_lines(updated))
    added = new - old
    # Bound diagnostics for huge rewrites without delaying the actual edit.
    if len(old) > 1000 or sum(added.values()) > 20:
        return

    def similarity(line, existing):
        if line == existing:
            return 1.0
        terms, old_terms = _tokens(SCOPE_TAG.sub('', line)), _tokens(SCOPE_TAG.sub('', existing))
        common = terms & old_terms
        if rule_scopes(line) != rule_scopes(existing) or len(common) < 2:
            return None
        score = len(common) / len(terms | old_terms)
        return score if score >= 1 / 3 else None

    repeats = [line for line in added if old[line]]
    removed = {line for line in old if not new[line]}
    moves = {}
    for score, gone, line in sorted(((similarity(line, gone), gone, line) for gone, line
                                     in _replaced_rules(original, edits, removed, set(added))
                                     if similarity(line, gone)), reverse=True):
        if gone not in moves and line not in moves.values():
            moves[gone] = (line, score)
    best = None
    for line in added:
        for existing in old:
            score = similarity(line, existing) if new[existing] else None
            if score and (best is None or score > best[0]):
                best = (score, existing, line)
    if not repeats and not moves and best is None:
        return
    source = source_key(source)
    count_of = 'SELECT count FROM repeated_rules WHERE source=? AND rule=?'
    hint = None
    with connect_log(engine.store, write=True) as db:
        db.execute('CREATE TABLE IF NOT EXISTS repeated_rules '
                   '(source TEXT, rule TEXT, count INTEGER, last_at REAL, PRIMARY KEY(source, rule))')
        for line in repeats:
            db.execute('INSERT INTO repeated_rules VALUES (?,?,2,?) ON CONFLICT(source,rule) '
                       'DO UPDATE SET count=count+1,last_at=excluded.last_at',
                       (source, hashlib.sha256(line.encode()).hexdigest(), time.time()))
        for gone, (line, score) in moves.items():
            old_key = hashlib.sha256(gone.encode()).hexdigest()
            row = db.execute(count_of, (source, old_key)).fetchone()
            if row is None:
                continue  # nothing stored to move
            key = hashlib.sha256(line.encode()).hexdigest()
            db.execute('DELETE FROM repeated_rules WHERE source=? AND rule=?', (source, old_key))
            db.execute('INSERT INTO repeated_rules VALUES (?,?,?,?) ON CONFLICT(source,rule) '
                       'DO UPDATE SET count=max(count,excluded.count),last_at=excluded.last_at',
                       (source, key, row[0], time.time()))
            count, = db.execute(count_of, (source, key)).fetchone()
            if hint is None or score > hint['similarity']:
                hint = {'existing': gone, 'similarity': round(score, 3), 'count': count,
                        'suggestion': 'The old line was replaced in this edit; repetition count moved to the new wording.'}
        if hint is None and best is not None:
            score, existing, line = best
            row = db.execute(count_of, (source, hashlib.sha256(existing.encode()).hexdigest())).fetchone()
            hint = {'existing': existing, 'similarity': round(score, 3), 'count': row[0] if row else 1,
                    'suggestion': ('The same rule was written again; repetition count increased.' if existing == line else
                                   'A similar rule already exists; count unchanged. If the new rule reverses '
                                   'the old one, replace the old line in the same edit; if it repeats it, '
                                   'merge both; if both still apply, keep both.')}
    return hint


def repeated_rules(store, vault, state, *, with_evidence=False):
    from vesper.source_filter import source_filter
    from vesper.writelog_db import authorized, connect_log
    with connect_log(store) as db:
        if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='repeated_rules'").fetchone():
            return []
        rows = db.execute('SELECT source, rule, count, last_at FROM repeated_rules ORDER BY count DESC, source, rule').fetchall()
    allowed = source_filter(vault, state)
    keys = {source for source, _, _, _ in rows}
    visible = authorized(store, vault, keys, 'internal')
    by_source = {}
    matched = []
    for source_hash, key, count, last_at in rows:
        record = visible.get(source_hash)
        if not record:
            continue
        source = record[0]
        if source not in by_source:
            lines = {}
            if Path(source).name == 'Rules.md' and allowed(source):
                raw = (Path(vault) / source).read_bytes()
                if hashlib.sha256(raw).hexdigest() == record[2]:
                    for line in _rule_lines(decode_utf8(raw)):
                        lines[hashlib.sha256(line.encode()).hexdigest()] = line
            by_source[source] = lines
        if key in by_source[source]:
            entry = {'line': by_source[source][key], 'count': count}
            if with_evidence:
                entry.update(source=source, last_at=last_at)
            matched.append(entry)
    return matched


def _is_main_companion_rules(engine, source):
    """True only for the vault's main companion Rules.md, never project-scoped Rules.md."""
    if Path(source).name != 'Rules.md':
        return False
    try:
        from vesper.companion_meta import directory
        target = directory(engine.root)
        if target is None or target.is_symlink():
            return False
        return (engine.root / source).resolve() == (target / 'Rules.md').resolve()
    except (OSError, ValueError, RuntimeError):
        return False


def _rule_budget_warning(engine, source, text):
    """Non-blocking soft-cap advisory when global rules in main Rules.md exceed GLOBAL_RULE_SOFT_CAP."""
    if not _is_main_companion_rules(engine, source):
        return None
    from vesper.companion_meta import GLOBAL_RULE_SOFT_CAP, count_rules
    counts = count_rules(text)
    if counts['global_rules'] <= GLOBAL_RULE_SOFT_CAP:
        return None
    return {
        'global_rules': counts['global_rules'],
        'cap': GLOBAL_RULE_SOFT_CAP,
        'scoped_pointers': counts['scoped_rules'],
        'hint': (
            f"memory/Rules.md has {counts['global_rules']} global rules "
            f"(soft cap {GLOBAL_RULE_SOFT_CAP}). Merge duplicates, prefer concrete examples "
            'over long ban lists, or move project-specific rules to '
            'projects/<project>/Rules.md with a [scope: <project>] pointer.'
        ),
    }


def _apply(engine, request, committed, finalize=None, *, preserve_timestamps=False, runtime_card=False):
    from vesper.util import _hash
    from vesper.note_metadata import staged_note
    if not isinstance(request, dict):
        raise ValueError('note-edit request must be an object')
    source = request.get('source')
    source_path(engine, source)
    # expected_source_hash is an alias with the same meaning; both may be sent only if equal.
    if 'expected_sha256' not in request and 'expected_source_hash' not in request:
        raise ValueError('expected_sha256 is required; use note-read first')
    if 'expected_sha256' in request and 'expected_source_hash' in request:
        if request['expected_sha256'] != request['expected_source_hash']:
            raise ValueError('expected_sha256 and expected_source_hash must match if both provided')
    expected = request.get('expected_source_hash', request.get('expected_sha256'))
    if expected is not None and (not isinstance(expected, str) or
                                 not re.fullmatch('[0-9a-f]{64}', expected)):
        raise ValueError('expected_sha256 must be a SHA-256 hex digest or null')
    _require_request_text(request)  # Before the lock: invalid text writes nothing at all.
    # 'text' is an alias for 'content' on new-file creation; both may be sent only if equal.
    # A null 'text' counts as absent, so a request without the alias behaves as before it.
    has_content = 'content' in request
    has_text = request.get('text') is not None
    if has_content and has_text:
        if type(request['content']) is not type(request['text']) or request['content'] != request['text']:
            raise ValueError("provide either 'content' or 'text', not both with different values")
    has_body = has_content or has_text
    body_value = request['content'] if has_content else request.get('text')
    stamp_entries = request.get('stamp_entries', False)
    if type(stamp_entries) is not bool:
        raise ValueError('stamp_entries must be boolean')
    idempotency_key = check_idempotency_key(request.get('idempotency_key'))
    refs = evidence_refs(engine, request.get('evidence_refs'), existing=False)
    with locked(engine) as folder:
        path = source_path(engine, source)  # Revalidate after waiting for the lock.
        source = path.relative_to(engine.root).as_posix()
        _refuse_tracked_view(engine, source)
        idempotency_file = None
        # Bind the key to the canonical request, so alias spellings cannot split a retry.
        canonical_fields = {}
        if has_body:
            canonical_fields['content'] = body_value
        if 'edits' in request:
            canonical_fields['edits'] = request['edits']
        if stamp_entries:
            canonical_fields['stamp_entries'] = True
        fingerprint = _request_digest(dict(canonical_fields,
                                           operation='note-edit', source=source,
                                           expected_sha256=expected, evidence_refs=refs))
        if idempotency_key is not None:
            idempotency_file = _idempotency_path(folder, idempotency_key)
            replay = _replay_idempotency(engine, idempotency_file, source, fingerprint, path, refs, finalize)
            if replay is not None:
                return replay
        refs = evidence_refs(engine, refs, source)
        raw = _bytes(path)
        actual = _hash(raw) if raw is not None else None
        if actual != expected:
            raise NoteConflict('source changed; note-read again and rebuild the targeted edits')
        from vesper import frontmatter as _fm
        now_ts = None

        def entry_times(value):
            nonlocal now_ts
            if preserve_timestamps or not stamp_entries or '{{vesper:now}}' not in value:
                return value
            if now_ts is None:
                now_ts = _fm.utc_now_iso()
            return _fm.stamp_entry_times(value, now_ts)

        if raw is None:
            # A missing note is a create. Same name gates as note-create, before any write.
            validate_source_name(source)
            refuse_unicode_alias(engine.root, source)
            if 'edits' in request or not has_body or not isinstance(body_value, str):
                raise ValueError('new source requires content (or text) and expected_sha256:null')
            text = entry_times(body_value)
            from vesper.frontmatter import parse as _parse_fm
            try:
                new_meta, _ = _parse_fm(text)
            except ValueError:
                new_meta = {}
            explicit_id = new_meta.get('id') if isinstance(new_meta, dict) else None
            if isinstance(explicit_id, str) and explicit_id.strip():
                engine._assert_unique_record_id(explicit_id, exclude_source=source)
        else:
            if has_body:
                raise ValueError('existing source requires nonempty targeted edits, not '
                                 + ('content' if has_content else 'text'))
            if 'edits' in request and not isinstance(request['edits'], list):
                raise ValueError('edits must be a list of {old, new} objects')
            if not request.get('edits'):
                raise ValueError('existing source requires nonempty targeted edits')
            original = text = decode_utf8(raw)
            _human(text)
            # Like checkpoint: any CRLF makes new edit text CRLF, so a note mixed by an older
            # LF edit heals instead of mixing further. A note without CRLF keeps exact bytes.
            # The line endings are read once, from the note as it stood before this request:
            # both how anchors match and how new text is written follow that one reading.
            crlf = '\r\n' in text
            for edit in request['edits']:
                if not isinstance(edit, dict):
                    raise ValueError('each edit must be an object')
                old, new = edit.get('old'), edit.get('new')
                # The empty source has one unambiguous insertion point. The full
                # source hash was checked under the writer lock above.
                empty_source_edit = raw == b'' and len(request['edits']) == 1 and old == ''
                if not isinstance(old, str) or (not old and not empty_source_edit) or not isinstance(new, str):
                    raise ValueError('each edit requires nonempty old and string new')
                matches = _anchor_matches(text, old, crlf)
                if not matches:
                    raise NoteConflict('edit anchor not found; must occur exactly once')
                if len(matches) > 1:
                    raise NoteConflict(f'edit anchor occurs {len(matches)} times; must occur exactly once')
                if new != old:  # An exact no-op leaves the matched bytes, line endings included.
                    start, end = matches[0]
                    text = _replace_anchor(text, start, end, entry_times(new), crlf)
        if source == 'memory/Session.md' and not (preserve_timestamps or runtime_card):
            # Only the established session-card heading syntax is protected. A normal
            # paragraph or event-date heading is still user-authored content.
            card_heading = re.compile(r'(?m)^## \d{4}-\d{2}-\d{2} \d{2}:\d{2} · [^\r\n]+ · [0-9a-f]{8}(?: [^\r\n]*)?\r?$')
            old_cards = Counter(card_heading.findall(original if raw is not None else ''))
            new_cards = Counter(card_heading.findall(text))
            if new_cards != old_cards:
                raise ValueError('Session card headings are runtime-owned; use checkpoint')
        _human(text)  # Do not create a managed source or convert a human note into one.
        updated = text.encode('utf-8')  # Keeps BOM and untouched CRLF bytes exactly.
        if updated == raw:
            res = {'status': 'unchanged', 'source': source, 'sha256': actual}
            _finalize_write(finalize, res, idempotency_file, fingerprint)
            if idempotency_file:
                _journal_idempotency(idempotency_file, res, fingerprint, 'committed')
            if refs:
                res['evidence_refs'] = refs
            return res
        # Check the actual replacement bytes before staging or backing up.
        # During a mixed-version update an older scanner has no size limit.
        from vesper.util import _check_source_size
        _check_source_size(len(updated))
        # Preserve the exact requested bytes. With the opt-in filter enabled,
        # reject a secret-bearing result instead of silently rewriting its anchors.
        _screen_note_edit_secrets(engine, text)
        # Validate dates, frontmatter, schema, surrogates, and ID uniqueness before writing to disk.
        if not _index_excluded(engine, source):
            from datetime import datetime as _dt
            from vesper import frontmatter as _fm
            from vesper.core_text import REJECTED_AT

            def _check_due_date(fields):
                if 'due_at' not in fields or fields['due_at'] is None:
                    return
                value = fields['due_at']
                try:
                    if not isinstance(value, str) or not REJECTED_AT.fullmatch(value):
                        raise ValueError('due_at')
                    _dt.fromisoformat(value)
                except ValueError as exc:
                    raise ValueError('due_at must be an ISO date or timestamp') from exc

            old_meta = {}
            if raw is not None:
                try:
                    old_meta, _, _, _ = _fm._parse_frontmatter(original)
                except (ValueError, RecursionError):
                    old_meta = {}
            cand_meta_preview, _, _, _ = _fm._parse_frontmatter(text)
            if not preserve_timestamps and cand_meta_preview.get('kind') != 'receipt' and cand_meta_preview.get('generated') is not True:
                if raw is None:
                    _fm.reject_model_timestamps(cand_meta_preview)
                    _check_due_date(cand_meta_preview)
                else:
                    _fm.assert_timestamps_unchanged(old_meta, cand_meta_preview)
                    if 'due_at' in cand_meta_preview and cand_meta_preview['due_at'] != old_meta.get('due_at'):
                        _check_due_date(cand_meta_preview)
                text = _fm.stamp_markdown_timestamps(text, is_new=(raw is None), now_ts=now_ts)
                updated = text.encode('utf-8')
                _check_source_size(len(updated))
            cand_record = engine._validate_candidate_markdown(source, text, updated)
            if cand_record is not None:
                engine._assert_unique_record_id(cand_record['id'], exclude_source=source)
        _screen_note_edit_secrets(engine, text)
        path.parent.mkdir(parents=True, exist_ok=True)
        path = source_path(engine, source)
        with staged_note(path, updated, expected_exists=raw is not None) as publish:
            backup = None
            if raw is not None:
                backups = folder / 'backups'
                _unlinked(backups)
                backups.mkdir(exist_ok=True, mode=0o700)
                backup = backups / (uuid.uuid4().hex + '.json')
                backup_dict = {'source': source, 'sha256': actual,
                               'bytes_base64': base64.b64encode(raw).decode('ascii')}
                if refs:
                    backup_dict['evidence_refs'] = refs
                with backup.open('x', encoding='utf-8', newline='') as out:
                    json.dump(backup_dict, out)
                    out.flush()
                    os.fsync(out.fileno())
            path = source_path(engine, source)
            _refuse_tracked_view(engine, path.relative_to(engine.root).as_posix())
            if _bytes(path) != raw:
                raise NoteConflict('external edit detected before replace; source preserved')
            details = {'source': source, 'written_sha256': _hash(updated),
                       'backup': backup.relative_to(engine.root).as_posix() if backup else None}
            journal = {'status': 'written', 'source': source, 'sha256': _hash(updated),
                       'backup': details['backup']}
            if idempotency_file:
                # Journal before replacement: a failure here leaves the source untouched.
                _journal_idempotency(idempotency_file, journal, fingerprint, 'pending')
            publish()
            if engine.writes is not None:
                engine.writes.append((source, actual, _hash(updated), bool(getattr(engine, '_refreshing', False))))
            committed.update(details)
        _fsync_parent(path)
        if _bytes(source_path(engine, source)) != updated:
            raise NoteConflict('external edit detected after replace; reread source')
        # Keep the lock through indexing so another participating writer cannot
        # change this source between the write and projection readback.
        result = engine.sync()
        if not _index_excluded(engine, source):
            with engine.store._connect() as db:
                row = db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id '
                                 'WHERE m.source=?', (source,)).fetchone()
            if (engine._source_issues(result, source) or not row or
                    json.loads(row[0]).get('source_sha256') != _hash(updated) or
                    _bytes(source_path(engine, source)) != updated):
                raise NoteConflict('source written but index readback failed; reread and run sync')
        else:
            if _bytes(source_path(engine, source)) != updated:
                raise NoteConflict('external edit detected after replace; reread source')
        written_details = dict(journal)
        # Derived homepage cells may update this source again. Finish them under
        # the writer lock before publishing the keyed operation's final hash.
        _finalize_write(finalize, written_details, idempotency_file, fingerprint)
        change = None
        if raw is not None and Path(source).name == 'Rules.md':
            try:
                similar = _similar_rule(engine, source, original, text, request.get('edits'))
            except Exception:
                similar = None  # Optional local diagnostics cannot invalidate a committed write.
            try:
                change = _rule_change(original, text, request.get('edits'))
            except Exception:
                change = None
            try:
                if (similar or change) and engine._protect(original)[1]:
                    similar = change = None  # Do not echo a secret the edit removed.
            except Exception:
                similar = change = None
            if similar:
                written_details['similar_rule'] = similar
        if Path(source).name == 'Rules.md':
            try:
                budget = _rule_budget_warning(engine, source, text)
            except Exception:
                budget = None  # Optional local diagnostics cannot invalidate a committed write.
            if budget:
                written_details['rule_budget'] = budget
        if idempotency_file:
            _seal_idempotency(idempotency_file, written_details, fingerprint, written_details)
        if change:
            written_details['rule_change'] = change  # Return rule text only in the live response.
    if refs:
        written_details['evidence_refs'] = refs
    return engine._write_diagnostics(written_details, result)
