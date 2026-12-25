"""MemoryStore SQLite engine and retrieval orchestration for Vesper.

Pure NLP, privacy/trust normalization, scope resolution, and context packing live in
vesper.core_text and are re-exported here for backwards compatibility.
"""
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time
import unicodedata

from vesper.core_text import *
from vesper.core_text import _ATTACHED_CASE, _BOOKKEEPING, _COMPOUND, _COVERAGE_FILLERS, _COVERAGE_WORD_MAX, _CountCache, _DEFAULTS, _H1_HEADING, _HYPHEN, _KASA_WORD, _LOOKUP_WORDS, _MARKDOWN_LINK, _MODULE_DIR, _NAMED_DAY, _NAME_SEPARATORS, _PRONOUN_ROOTS, _SENSITIVE_FOLD, _SHORT_ROOT_SUFFIXES, _SNIPPET_TOKEN, _STATUS_FOLD, _STOCK_RULE_HEADING, _STOCK_RULE_TITLE_TERMS, _STRICT_FILLER_SURFACES, _SUFFIXES, _SUFFIXES_BY_LAST, _TAG_LINE, _VOICELESS, _VOWELS, _VOWEL_LOSS, _VOWEL_LOSS_AFTER, _WEB_LINK, _WHOLE_WORDS, _WIKI_LINK, _WORD_END, _allowed_statuses, _attaches, _check_deadline, _check_record_depth, _clip_to, _clipped_size, _compound_spans, _compounds, _context_budget, _context_deadline, _counts_version, _cyclic_supersedes, _delivered_text, _delivered_typo_corrections, _delivery_view, _detail_terms, _dictation_aliases, _dictionary_expansion, _dominant_top_score, _explicit_query_tokens, _fold, _fold_privacy_token, _fold_query_roots, _guess_weights, _harmonizes, _in_package_container, _interleave_rankings, _is_absolute_cross_platform, _is_closed_task, _is_privacy_truthy, _is_task, _json, _link_fold, _link_keys, _link_topic, _link_weight, _list_snippet, _list_title, _locate_matching_passage, _marker, _name_candidates, _name_expansion, _name_match_score, _named_day_hits, _naming_lines, _particle_stripped_tokens, _path_redirected, _plain_link, _privacy_alias_match, _privacy_tag_match, _query_compounds, _query_roots, _receipt_lf, _receipt_same_summary, _rejected_inference, _rejection_kind, _resolve_state_path, _scope_entry_label, _scope_folder_exists, _scope_key, _scope_path, _scope_warning, _settings_bytes, _short_root, _skipped_scope_targets, _specific_names, _spelling_key, _status_allowed, _status_value, _status_word, _stem, _strict_query_tokens, _strict_terms, _supersedes_key, _supersedes_matches, _term_dictionary, _token_counts, _tokens, _trust_denied, _trust_items, _trust_variant, _trusted_record, _untrusted, _untrusted_canonical, _imported_clip_note, _within_edits

class MemoryStore:
    def __init__(self, state_dir, vault_root, read_only=False, busy_timeout=10):
        self.read_only = bool(read_only)
        # Seconds a connection waits for another process's write lock. A hook reading
        # while the sync worker commits passes its remaining budget instead of the default.
        self.busy_timeout = float(busy_timeout)
        self.vault_root = Path(vault_root).expanduser().resolve()
        if not self.vault_root.is_dir():
            raise ValueError("vault_root must be an existing directory")
        self.state_dir = Path(state_dir).expanduser().resolve()
        if self.state_dir.is_relative_to(self.vault_root):
            raise ValueError("runtime must be outside vault")
        self.database = self.state_dir / "memory.sqlite3"
        if self.database.is_symlink():
            raise ValueError("database must not be a symlink")
        if self.read_only:
            if not self.state_dir.is_dir() or not self.database.is_file():
                raise ValueError("read-only runtime is not initialized")
            try:
                with self._connect() as db:
                    binding = db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()
                    self._read_write_log_binding(db)
            except sqlite3.Error as exc:
                raise ValueError("read-only runtime is not initialized") from exc
            if not binding:
                raise ValueError("read-only runtime is not bound to a vault")
            if not same_vault_spelling(binding[0], str(self.vault_root)):
                raise ValueError("runtime belongs to another vault")
            self.vault_binding = binding[0]
            return
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_dir.chmod(0o700)
        with self._connect() as db:
            if not db.execute("PRAGMA page_count").fetchone()[0]:
                # Only a new file can take this without a VACUUM: pages freed by event retention
                # return to the file system in bounded steps (#585). Older releases read it unchanged.
                db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events(
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    record TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_record_sequence ON events(record_id,sequence);
            """)
            root = str(self.vault_root)
            binding = db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()
            if binding and not same_vault_spelling(binding[0], root):
                raise ValueError("runtime belongs to another vault")
            if not binding and db.execute("SELECT COUNT(*) FROM records").fetchone()[0]:
                raise ValueError("unbound existing runtime requires explicit migration")
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('vault_root',?)", (root,))
            # The recorded spelling stays as it is: the bound logs and the installer's rebind
            # carry that exact text, and a rewrite would flip it on every open from the other side.
            self.vault_binding = binding[0] if binding else root
            # Stable across a supported vault move, distinct for a new index at the same path.
            # total_changes, not rowcount: Python 3.12 under a Turkish locale reports -1 for an ignored INSERT.
            before = db.total_changes
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('index_id', lower(hex(randomblob(16))))")
            if db.total_changes != before and os.path.lexists(self.state_dir / 'writes.sqlite3'):
                # A rebuilt index may sit beside a previous index's log. Keep that log intact,
                # even if locked, and persist the new log choice before any writer can use it.
                db.execute("INSERT OR REPLACE INTO metadata SELECT 'write_log_generation', value FROM metadata "
                           "WHERE key='index_id'")
            self._read_write_log_binding(db)
        self.database.chmod(0o600)

    def _read_write_log_binding(self, db):
        metadata = dict(db.execute("SELECT key, value FROM metadata WHERE key IN ('index_id', 'write_log_generation')"))
        self.index_id = metadata.get('index_id')
        self.write_log_generation = metadata.get('write_log_generation')

    @contextmanager
    def _connect(self):
        timeout = self.busy_timeout
        deadline = _context_deadline.get()
        if deadline is not None:
            timeout = min(timeout, max(0, deadline - time.monotonic()))
        if self.read_only:
            from vesper.fastpath import sqlite_file_uri
            db = sqlite3.connect(sqlite_file_uri(self.database, "mode=ro"), uri=True, timeout=timeout)
            db.execute("PRAGMA query_only=ON")
        else:
            db = sqlite3.connect(self.database, timeout=timeout)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _require_writable(self):
        if self.read_only:
            raise ValueError("read-only runtime does not permit writes")

    def close(self):
        """Connections are scoped to each operation; provided for callers."""

    def context_for(self, harness, query, *, deadline=None, write_passages=True, **kwargs):
        # write_passages=False: a standalone job (vesper.py hook run) leaves passages.json as it is.
        if deadline is None:
            return self._context_for(harness, query, write_passages=write_passages, **kwargs)
        with _context_budget(deadline):
            return self._context_for(harness, query, write_passages=write_passages, **kwargs)

    def _verify_delivered(self, result):
        """Validate each delivered row against the source from the same packing pass.

        List rows intentionally omit hashes. Always use the paired full source
        for them, and keep the public and internal projections aligned.
        """
        records = result.get("records") if isinstance(result, dict) else None
        if not records:
            return result
        sources = getattr(result, 'sources', None) or records
        indices = []
        for i, row in enumerate(records):
            if i >= len(sources):
                continue
            source = sources[i]
            path, expected = source.get("source"), source.get("source_sha256")
            if (not path or not expected or row.get("source") != path or row.get("id") != source.get("id")
                    or row.get("source_sha256", expected) != expected):
                continue
            try:
                self._source(path)
                if hashlib.sha256((self.vault_root / path).read_bytes()).hexdigest() == expected:
                    indices.append(i)
            except (ValueError, OSError):
                continue
        if len(indices) == len(records):
            return result

        kept = [records[i] for i in indices]
        ids = {row["id"] for row in kept}
        result.update(records=kept, abstained=not kept,
                      stale_count=result.get("stale_count", 0) + len(records) - len(kept),
                      truncated=bool(result.get("omitted_count") or any(r.get("text_truncated") for r in kept)))
        if "citations" in result:
            result["citations"] = [{"id": r["id"], "source": r["source"]} for r in kept]
        result["used_chars"] = sum(len(_json(r)) for r in kept + result.get("citations", []))
        for key in ("sources", "scores"):
            values = getattr(result, key, None)
            if values is not None:
                setattr(result, key, tuple(values[i] for i in indices))
        for key in ("evidence", "wider", "extensions", "query"):
            mapping = getattr(result, key, None)
            if isinstance(mapping, dict):
                setattr(result, key, {k: v for k, v in mapping.items() if k in ids})
        # Corrections are derived from delivered text and could refer to a removed row.
        for key in ("corrected_terms", "also_corrected_terms", "query_corrections", "also_query_corrections"):
            result.pop(key, None)
        return result

    def _context_for(self, harness, query, *, write_passages=True, **kwargs):
        if kwargs.get("strict") is True and self.STRICT_PASSAGES and not kwargs.get("list_mode"):
            try:
                if _MODULE_DIR not in sys.path:
                    sys.path.insert(0, _MODULE_DIR)
                from vesper.passage import context_for as passage_context
                return self._verify_delivered(
                    passage_context(self, harness, query, write=write_passages, fallback_pending=True, **kwargs)
                )
            except ContextDeadlineExceeded:
                raise
            except Exception:
                pass  # a real failure or a still-building index keeps the note-level path
        return self._verify_delivered(shared_context(self, harness, query, **kwargs))

    def _source(self, value, *, _resolved=None):
        if not isinstance(value, str) or not value:
            raise ValueError("source must be an existing vault-relative file")
        # Canonical POSIX names need no extra Path just to parse and return
        # the same spelling. Both paths below use the original fresh resolver,
        # containment, file and checkout checks, even on consecutive reads.
        if os.name == "posix" and not {"", ".", ".."}.intersection(value.split("/")):
            relative = value
        else:
            parsed = Path(value)
            if parsed.is_absolute():
                raise ValueError("source must be an existing vault-relative file")
            if ".." in parsed.parts:
                raise ValueError("source traversal rejected")
            relative = parsed.as_posix()
        path = self.vault_root / value
        target = _resolved if _resolved is not None and path.is_relative_to(self.vault_root) else None
        if target is not None:
            # A file or directory can become a symlink after the scan's first read.
            # Check ancestors above the vault too. Moving a parent and replacing
            # it with a symlink can preserve the root's inode and change its realpath.
            cursor = str(path)
            while (parent := os.path.dirname(cursor)) != cursor:
                if _path_redirected(cursor):
                    target = None
                    break
                cursor = parent
        if target is None:
            target = path.resolve()
        if not target.is_relative_to(self.vault_root) or not target.is_file():
            raise ValueError("source missing or outside vault")
        if inside_nested_checkout(self.vault_root, target):
            raise ValueError("source belongs to a nested Git repository")
        return relative

    def _validate(self, record, *, _resolved_source=None, _raw_bytes=None):
        if not isinstance(record, dict):
            raise ValueError("record must be an object")
        _check_record_depth(record)
        record = json.loads(_json(record))
        if not isinstance(record.get("id"), str) or not record["id"].strip():
            raise ValueError("record id required")
        if not isinstance(record.get("text"), str):
            raise ValueError("record text required")
        # Sync shares its checked realpath; still recheck existence/type and reread
        # the source here so edits during the scan cannot validate stale bytes.
        if _raw_bytes is not None:
            raw_source = record.get("source")
            if not isinstance(raw_source, str) or not raw_source.strip():
                raise ValueError("relative source path required")
            candidate = Path(raw_source)
            if candidate.is_absolute() or ".." in candidate.parts:
                raise ValueError("relative source path required")
            resolved = (self.vault_root / candidate).resolve()
            if not resolved.is_relative_to(self.vault_root):
                raise ValueError("source outside vault")
            if inside_nested_checkout(self.vault_root, resolved):
                raise ValueError("source belongs to a nested Git repository")
            record["source"] = candidate.as_posix()
            record["source_sha256"] = hashlib.sha256(_raw_bytes).hexdigest()
        else:
            record["source"] = self._source(record.get("source"), _resolved=_resolved_source)
            record["source_sha256"] = hashlib.sha256((self.vault_root / record["source"]).read_bytes()).hexdigest()
        current = record.get("updated_at")
        if current is None or (isinstance(current, str) and not current.strip()):
            # Obsidian templates date notes as updated/modified, so without these the
            # recency tie-break is empty for every note. Non-ISO text would sort as ancient,
            # and file mtime is not a date: synced vaults rewrite it.
            for alias in RECENCY_ALIASES:
                value = record.get(alias)
                if isinstance(value, str):
                    v = value.strip()
                    # YYYY/MM/DD, or day-first DD.MM.YYYY / DD-MM-YYYY / DD/MM/YYYY as Turkish
                    # templates write it. A converted value must be a real date: month-first text such
                    # as 12/31/2026 stays unset instead of becoming 2026-31-12.
                    m = re.match(r"^(\d{4})/(\d{2})/(\d{2})(.*)$", v)
                    parts = (m[1], m[2], m[3], m[4]) if m else None
                    if parts is None:
                        m = re.match(r"^(\d{2})([-/.])(\d{2})\2(\d{4})(.*)$", v)
                        parts = (m[4], m[3], m[1], m[5]) if m else None
                    if parts is not None:
                        try:
                            datetime(int(parts[0]), int(parts[1]), int(parts[2]))
                        except ValueError:
                            continue
                        v = f"{parts[0]}-{parts[1]}-{parts[2]}{parts[3]}"
                    if re.match(r"^\d{4}-\d{2}-\d{2}", v):
                        record["updated_at"] = v
                        break
        # Obsidian templates commonly emit empty YAML keys (e.g. `project:`, `kind:`,
        # `status:`, `updated_at:`) which parse as None. Drop empty optional fields and
        # default an empty kind to "note", while never relaxing privacy or trust fields.
        for field in ("project", "status", "updated_at", "created_at", "due_at"):
            if field in record:
                val = record[field]
                if val is None or (isinstance(val, str) and not val.strip()):
                    record.pop(field, None)
        if "kind" in record:
            kind_val = record["kind"]
            if kind_val is None or (isinstance(kind_val, str) and not kind_val.strip()):
                record["kind"] = "note"
        for field in ("project", "kind", "status", "updated_at"):
            if field in record and not isinstance(record[field], str):
                raise ValueError(field + " must be a string")
        if _rejection_kind(record):
            if record.get("validity", "current") not in ("current", "rejected"):
                raise ValueError("inference validity must be current or rejected")
            for field in ("rejected_reason", "rejected_at"):
                if field in record and not isinstance(record[field], str):
                    raise ValueError(field + " must be a string")
            if record.get("validity") == "rejected":
                if not isinstance(record.get("rejected_reason"), str) or not record["rejected_reason"].strip():
                    raise ValueError("rejected_reason required for rejected validity")
                # A date or an RFC 3339-style timestamp. The explicit grammar keeps acceptance
                # identical across Python versions (3.14 fromisoformat also takes T24:00).
                rejected_at = record.get("rejected_at")
                if not isinstance(rejected_at, str) or not REJECTED_AT.fullmatch(rejected_at):
                    raise ValueError("rejected_at must be an ISO date or timestamp for rejected validity")
                try:
                    datetime.fromisoformat(rejected_at)
                except ValueError as exc:
                    raise ValueError("rejected_at must be an ISO date or timestamp for rejected validity") from exc
        record.setdefault("facts", {})
        if not isinstance(record["facts"], dict):
            raise ValueError("facts must be an object")
        record.setdefault("revision", 1)
        if type(record["revision"]) is not int or not 1 <= record["revision"] <= MAX_REVISION:
            raise ValueError("positive revision required (at most %d)" % MAX_REVISION)
        record, _, _ = normalize_privacy_metadata(record)
        record, _ = normalize_trust_metadata(record)
        record.setdefault("visibility", "internal")
        if record["visibility"] not in VALID_VISIBILITIES:
            raise ValueError("invalid visibility (expected public, internal, or private)")
        if "workspace_readers" in record:
            readers = record["workspace_readers"]
            if (not isinstance(readers, list) or any(not isinstance(value, str) or not value.strip()
                                                     for value in readers) or len(set(readers)) != len(readers)):
                raise ValueError("workspace_readers must be distinct nonempty workspace ids")
        supersedes = record.get("supersedes", [])
        if isinstance(supersedes, str):
            supersedes = [supersedes]
        if not isinstance(supersedes, list) or not all(isinstance(v, str) for v in supersedes):
            raise ValueError("supersedes must contain record ids")
        if record["id"] in supersedes:
            raise ValueError("record cannot supersede itself")
        record["supersedes"] = supersedes
        return record

    def ingest(self, record):
        self._require_writable()
        record = self._validate(record)
        payload = _json(record)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload FROM records WHERE id=?", (record["id"],)).fetchone()
            if old:
                if old[0] != payload:
                    raise RevisionConflict("existing id; use update_task with expected revision")
            else:
                db.execute("INSERT INTO records VALUES (?,?)", (record["id"], payload))
                db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('ingest',?,?,?)", (record["id"], record["revision"], payload))
        return record

    def update_task(self, id, expected_revision, changes):
        self._require_writable()
        if not isinstance(changes, dict) or {"id", "revision"} & changes.keys():
            raise ValueError("id and revision cannot be changed")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM records WHERE id=?", (id,)).fetchone()
            if not row:
                raise KeyError(id)
            record = json.loads(row[0])
            if type(expected_revision) is not int or record["revision"] != expected_revision:
                raise RevisionConflict("revision conflict; reread source")
            record.update(changes)
            record["revision"] = expected_revision + 1
            record = self._validate(record)
            db.execute("UPDATE records SET payload=? WHERE id=?", (_json(record), id))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='search_docs'").fetchone():
                from vesper.search_index import invalidate
                invalidate(db, {id})
            if "visibility" in changes or "trust" in changes:
                try:
                    (self.state_dir / "token-counts.json").unlink(missing_ok=True)
                except OSError:
                    pass  # This optional cache does not authorize reads.
            db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('update',?,?,?)", (id, record["revision"], _json(record)))
        return record

    def history(self, record_id, audience="internal"):
        """Source-verified immutable snapshots, ordered by global event sequence.

        Databases created before events were added have no invented prehistory.
        A verified current source authorizes historical revisions of that record;
        each event still has to pass the requested visibility boundary. A record
        that synchronization deleted (source removed or no longer valid) keeps its
        audit trail: the snapshot stored in its final delete event sets the
        boundary instead, because there is no current source left to verify.
        Old snapshots expire under vesper.retention; the newest event of a
        current record is always kept (#585).
        """
        if audience not in ("public", "internal", "private"):
            raise ValueError("invalid audience")
        allowed = {"public"} if audience == "public" else {"public", "internal"} if audience == "internal" else {"public", "internal", "private"}
        with self._connect() as db:
            current = db.execute("SELECT payload FROM records WHERE id=?", (record_id,)).fetchone()
            rows = db.execute("SELECT sequence,event_type,record_id,revision,record FROM events WHERE record_id=? ORDER BY sequence", (record_id,)).fetchall()
            quarantined = {}
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_view_history'").fetchone():
                quarantined = dict(db.execute("SELECT source,through_sequence FROM receipt_view_history"))
        if not rows or (not current and rows[-1][1] != "delete"):
            return []
        boundary = json.loads(current[0] if current else rows[-1][4])
        boundary = self._homepage_policy([boundary])[0]
        # A formerly indexed receipt view cannot authorize its own leaked audit
        # trail. Later clean notes at a retired path have sequences past the cutoff.
        if rows[-1][0] <= quarantined.get(boundary.get("source"), 0):
            return []
        if effective_visibility(boundary) not in allowed or _untrusted(boundary):
            return []
        if current:
            try:
                source = self._source(boundary.get("source"))
                actual = hashlib.sha256((self.vault_root / source).read_bytes()).hexdigest()
                if actual != boundary.get("source_sha256"):
                    return []
            except (ValueError, OSError, TypeError):
                return []
        return [{"sequence": row[0], "event_type": row[1], "record_id": row[2], "revision": row[3],
                 "record": dict(record, remote_allowed=False) if boundary.get('remote_allowed') is False else record}
                for row in rows if effective_visibility(record := json.loads(row[4])) in allowed and
                row[0] > quarantined.get(record.get("source"), 0) and not _untrusted(record)]

    def submit_receipt(self, event_id, summary, refs, harness, links=None):
        self._require_writable()
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id required")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("summary required")
        if harness not in HARNESSES + ("manual",):
            raise ValueError("unsupported harness")
        if not isinstance(refs, list) or not refs:
            raise ValueError("source refs required")
        summary = _receipt_lf(summary)
        event = {"event_id": event_id, "summary": summary, "refs": [self._source(ref) for ref in refs], "harness": harness}
        if links:
            if not isinstance(links, list) or len(links) > MAX_RECEIPT_LINKS or not all(
                    isinstance(link, str) and _plain_link(link) for link in links):
                raise ValueError("links must be http(s) URLs without spaces or credentials")
            event["links"] = list(links)
        payload = _json(event)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if receipt_forgotten(self.vault_root, hashlib.sha256(event_id.encode('utf-8')).hexdigest()):
                raise ReceiptConflict('Receipt was explicitly forgotten')
            old = db.execute("SELECT payload FROM receipts WHERE id=?", (event_id,)).fetchone()
            if old:
                previous = json.loads(old[0])
                if (not _receipt_same_summary(previous["summary"], summary) or
                        (previous["refs"], previous.get("links")) != (event["refs"], event.get("links"))):
                    raise ReceiptConflict("event_id reused with different payload")
                event = previous
            db.execute("INSERT OR IGNORE INTO receipts VALUES (?,?)", (event_id, payload))
        return dict(event, id=event_id, status="succeeded")

    def retrieve(self, query, project=None, audience="internal", statuses=None, limit=5, budget_chars=8000, strict=False, today=None, explicit=False, share="top", list_mode=False, also=None, near_name=False, term_dictionary=False):
        # explicit=True is the `vesper.py context` command: see the unscoped explicit rules below.
        return self._retrieve(query, project, audience, statuses, limit, budget_chars, strict=strict, today=today,
                              explicit=explicit, share=share, list_mode=list_mode, also=also, near_name=near_name,
                              term_dictionary=term_dictionary)

    def candidates(self, query, project=None, audience="internal", statuses=None, limit=32, strict=False, today=None,
                   *, due_tiebreak=False):
        """Bounded eligible candidates before any final context packing.

        Callers must build separately bounded provider cards and pack final output.
        A long leading source must not hide later candidates from a reranker.
        due_tiebreak: rank a topic as the context command does, an overdue task first only on
        equal relevance (#1705). Provider pools keep the fixed due bonus (#503).
        """
        if type(limit) is not int or not 0 <= limit <= 128:
            raise ValueError("candidate limit must be 0..128")
        return self._retrieve(query, project, audience, statuses, limit, 0,
                              strict=strict, candidate_only=True, today=today, due_tiebreak=due_tiebreak)

    def snapshot_context(self, audience="internal", budget_chars=6000, limit=5, project=None, today=None):
        """Explicit bounded current-state snapshot; normal empty queries abstain."""
        return self._retrieve("", project=project, audience=audience, statuses=("active", "waiting", "inbox"),
                              limit=limit, budget_chars=budget_chars, snapshot=True, today=today)

    def due_tasks_context(self, audience="internal", budget_chars=1500, limit=5, project=None, today=None):
        """Bounded due task snapshot when ambient snapshot is skipped."""
        if audience not in ("public", "internal", "private"):
            raise ValueError("invalid audience")
        today_iso = str(today)[:10] if today else date.today().isoformat()
        with self._connect() as db:
            rows = db.execute("SELECT payload FROM records WHERE payload LIKE '%\"due_at\"%' ORDER BY id")
            records = [json.loads(row[0]) for row in rows]
        records = [record for record in records if is_due_task(record, today_iso)]
        # Most openings have no due task: do not decode the whole index on that path.
        # When tasks exist, supersession must still see every trusted record, including
        # non-task and private replacements that the delivery audience cannot see.
        if not records:
            return pack_context([], limit, budget_chars)
        superseded = self._superseded_ids()
        eligible, stale_count = self._eligible(audience=audience, project=project, records=records)
        due_records = [r for r in eligible if r["id"] not in superseded]
        due_records.sort(key=lambda r: (str(r.get("due_at", ""))[:10], r.get("id", "")))
        return pack_context(due_records, limit, budget_chars, stale_count)

    def source_snapshot(self, source_names, audience="internal", budget_chars=3000, source_directory=None, text_transform=None):
        """Return a bounded, source-verified continuity set in requested order."""
        if (not isinstance(source_names, (list, tuple)) or
                not all(isinstance(name, str) and name and "/" not in name and "\\" not in name
                        for name in source_names) or
                type(budget_chars) is not int or budget_chars < 0):
            raise ValueError("invalid source snapshot request")
        if audience not in ("public", "internal", "private"):
            raise ValueError("invalid audience")
        allowed = {"public"} if audience == "public" else {"public", "internal"} if audience == "internal" else {"public", "internal", "private"}
        # Decode only rows that can match; the full Python gates below still decide.
        # Markdown-owned records: sync writes markdown_sources(id, source) in the same
        # transaction as the payload, so their basenames are read from that small table.
        # Other records (ingest): every writer stores _json() payloads, so a matching
        # source contains the name exactly as _json() serializes it (Unicode, escapes).
        # Both are supersets of the matches; anything unusual keeps the full scan.
        needles = list(dict.fromkeys(_json(name)[1:-1] for name in source_names))
        wanted = set(source_names)
        with self._connect() as db:
            try:
                db.execute("BEGIN")
                from vesper.learning import _verified_map
                if (isinstance(source_directory, str) and len(wanted) <= 128
                        and _verified_map(db)):
                    # Companion openings know the exact directory. Use the
                    # existing markdown_source_lookup index in this snapshot.
                    paths = [(Path(source_directory) / name).as_posix() for name in wanted]
                    marks = ",".join("?" * len(paths))
                    owned = db.execute("SELECT id, source FROM markdown_sources WHERE source IN ("
                                       + marks + ")", paths).fetchall() if paths else []
                    total_rows = len(owned)
                else:
                    owned = db.execute("SELECT id, source FROM markdown_sources").fetchall()
                    total_rows = db.execute("SELECT count(*) FROM records").fetchone()[0]
            except sqlite3.OperationalError:
                owned = None  # a store that never synced Markdown has no ownership table
                total_rows = None
            ids = None if owned is None else sorted(id for id, source in owned if Path(source).name in wanted)
            if ids is not None and total_rows == len(owned) and len(ids) <= 512:
                if not ids:
                    records = []
                else:
                    query = "SELECT payload FROM records WHERE id IN (" + ",".join("?" * len(ids)) + ") ORDER BY id"
                    records = [json.loads(row[0]) for row in db.execute(query, ids)]
            elif ids is None or len(needles) > 128 or len(ids) > 512:
                query, params = "SELECT payload FROM records ORDER BY id", ()
                records = [json.loads(row[0]) for row in db.execute(query, params)]
            else:
                other = "id NOT IN (SELECT id FROM markdown_sources) AND (" + (
                    " OR ".join("instr(payload, ?) > 0" for _ in needles) or "0") + ")"
                clause = ("id IN (" + ",".join("?" * len(ids)) + ") OR (" + other + ")") if ids else other
                query, params = "SELECT payload FROM records WHERE " + clause + " ORDER BY id", ids + needles
                records = [json.loads(row[0]) for row in db.execute(query, params)]
        records = self._homepage_policy(records)
        candidates = {name: [] for name in source_names}
        stale_count = 0
        for record in records:
            if sensitive_source(record.get("source")):
                continue
            if effective_visibility(record) not in allowed or _untrusted(record) or _rejected_inference(record):
                continue
            source = record.get("source", "")
            if source_directory is not None and Path(source).parent.as_posix() != source_directory:
                continue
            name = Path(source).name
            if name not in candidates:
                continue
            try:
                self._source(source)
                actual = hashlib.sha256((self.vault_root / source).read_bytes()).hexdigest()
                if actual != record.get("source_sha256"):
                    stale_count += 1
                    continue
            except (ValueError, OSError):
                stale_count += 1
                continue
            preferred = 0 if any(part.casefold().endswith(("companion", "echo")) for part in Path(source).parts[:-1]) else 1
            candidates[name].append((preferred, len(source), source, record))
        chosen = []
        missing = []
        for name in source_names:
            if not candidates[name]:
                missing.append(name)
                continue
            record = min(candidates[name], key=lambda item: item[:3])[3]
            chosen.append({key: record[key] for key in ("id", "source", "title", "kind", "status", "updated_at") if key in record})
            text = record.get("text", "")
            chosen[-1]["text"] = text_transform(name, text) if text_transform else text
        result = {"records": chosen, "citations": [{"id": record["id"], "source": record["source"]} for record in chosen],
                  "requested_sources": list(source_names), "missing_sources": missing,
                  "stale_excluded": stale_count, "truncated": False}
        empty = json.loads(json.dumps(result))
        for record in empty["records"]:
            record["text"] = ""
        available = budget_chars - len(_json(empty))
        if available < 0:
            return {"records": [], "citations": [], "requested_sources": list(source_names),
                    "missing_sources": list(source_names), "stale_excluded": stale_count,
                    "truncated": bool(chosen)}
        share = available // max(1, len(chosen))
        # A record shorter than its share hands the rest to the longer ones (#374): an equal
        # split cut a 45k Rules.md to its fifth of the bound while the handoff files used a
        # fraction of theirs, so the companion layer clipped and counted rules on a fragment.
        lengths, left = sorted(len(record["text"]) for record in chosen), available
        for index, length in enumerate(lengths[:-1]):
            if length > share:
                break
            left -= length
            share = left // (len(lengths) - index - 1)
        marker = "[truncated]"
        for record in chosen:
            text = record["text"]
            if len(text) > share:
                keep = max(0, share - len(marker) - 1)
                name = Path(record["source"]).name
                if not keep:
                    record["text"] = marker
                elif name == "Journal.md":
                    record["text"] = marker + "\n" + text[-keep:]
                elif name == "Rules.md" and keep > 1:
                    # Head and tail, as the companion layer shows a rule set: the head holds
                    # the summary and the oldest rules, the tail the newest corrections (#374).
                    keep -= 1
                    record["text"] = text[:keep - keep // 2] + "\n" + marker + "\n" + text[len(text) - keep // 2:]
                else:
                    record["text"] = text[:keep] + "\n" + marker
                result["truncated"] = True
        prefix, suffix, middle = marker + "\n", "\n" + marker, "\n" + marker + "\n"
        while any(record["text"] for record in chosen):
            # JSON escapes can still overflow; cut the whole excess at once. One character
            # per pass re-serialized the result for every newline of a long record (#374).
            over = len(_json(result)) - budget_chars
            if over <= 0:
                break
            record = max(chosen, key=lambda item: len(item["text"]))
            text = record["text"]
            if text.startswith(prefix) and len(text) > len(prefix):
                record["text"] = prefix + text[len(prefix) + over:]
            elif text.endswith(suffix) and len(text) > len(suffix):
                record["text"] = text[:max(0, len(text) - len(suffix) - over)] + suffix
            elif Path(record["source"]).name == "Rules.md" and text.find(middle) > 0:
                head, tail = text.split(middle, 1)
                record["text"] = head[:max(0, len(head) - over)] + middle + tail
            else:
                record["text"] = text[:max(0, len(text) - over)]
            result["truncated"] = True
        return result

    @staticmethod
    def _lexical_weights(ranked, terms, vocabularies):
        """(weight, shared_count, record) for every candidate; see the strict comment for the formula."""
        frequency = {}
        for vocabulary in vocabularies.values():
            for token in terms & vocabulary:
                frequency[token] = frequency.get(token, 0) + 1
        total = max(1, len(vocabularies))
        idf_max = math.log((total + 1) / 2) + 1
        weighted = []
        for shared_count, record in ranked:
            vocabulary = vocabularies[record["id"]]
            weight = sum(math.log((total + 1) / (frequency.get(token, 0) + 1)) + 1 for token in terms & vocabulary)
            weighted.append((weight / idf_max / math.log(10 + len(vocabulary)), shared_count, record))
        return weighted

    @staticmethod
    def _by_weight(weighted, tie_priority_ids=frozenset()):
        weighted.sort(key=lambda item: (item[0], item[1]["id"] in tie_priority_ids,
                                        item[1].get("updated_at", ""), item[1]["id"]), reverse=True)
        return weighted

    @staticmethod
    def _name_candidates(record):
        return _name_candidates(record)

    @staticmethod
    def _name_match_score(record, terms):
        return _name_match_score(record, terms)

    is_due_task = staticmethod(is_due_task)

    def _strict_rank(self, ranked, terms, vocabularies, name_scores=None, today=None, allowed_statuses=None,
                     link_terms=frozenset()):
        """Keep meaningful matches without making one-word queries impossible."""
        min_shared = min(self.STRICT_MIN_SHARED, len(terms))
        min_weight = self.STRICT_SINGLE_TERM_MIN_WEIGHT if len(terms) == 1 else self.STRICT_MIN_WEIGHT
        today_iso = str(today)[:10] if today else date.today().isoformat()
        weighted = []
        due_ids = set()
        details = _detail_terms(terms - link_terms) if name_scores else set()
        matches = {}
        for weight, shared_count, record in self._lexical_weights(ranked, terms, vocabularies):
            if shared_count >= min_shared and weight >= min_weight:
                if link_terms:
                    weight *= _link_weight(terms & vocabularies[record["id"]], link_terms)
                if is_due_task(record, today_iso):
                    due_ids.add(record["id"])
                elif allowed_statuses is None and _is_closed_task(record):
                    weight -= self.CLOSED_TASK_PENALTY
                weighted.append((weight, record))
                if len(details) >= 3 and weight >= 0:
                    matches[record["id"]] = len(details & vocabularies[record["id"]])
        if name_scores:
            names = _specific_names(name_scores, matches, len(details))
            weighted = [(weight + self.NAME_MATCH_STRICT_WEIGHT * names.get(record["id"], 0), record)
                        for weight, record in weighted]
        return self._by_weight(weighted, due_ids)

    BM25_K1 = 1.5
    BM25_B = 0.75
    NAME_MATCH_WEIGHT = 20.0
    NAME_MATCH_STRICT_WEIGHT = 10.0
    DUE_BONUS = 50.0
    CLOSED_TASK_PENALTY = 50.0

    def _weighted_rank(self, ranked, terms, term_counts, name_scores=None, today=None, allowed_statuses=None,
                       factors=None, task_field_matches_only=frozenset(), *, due_tiebreak=False,
                       link_terms=frozenset(), dotted_scores=None, guess_weights=None, day_hits=(),
                       background=(0, 0)):
        """Order without dropping anything: Okapi BM25 over stem counts, no thresholds.

        A raw shared-term count favours whichever note has the largest vocabulary, so one long
        hub note can win every query; a presence-only idf weight still cannot tell a note that
        is about a term from one that mentions it once. Records with no shared term (scoped
        listings, snapshots) weigh 0 and keep their previous updated_at order. factors scales
        the BM25 part of a record's weight only (opt-in dominant-project demotion); name, due
        and closed-task adjustments keep their size, so a negative weight is never raised.
        In explicit topic searches, due tasks break ties without changing the score.
        """
        # The term index skips only rows with zero hits. They still contribute
        # to corpus size and average document length, hence BM25 normalisation.
        total = len(term_counts) + background[0]
        lengths = {rid: sum(counts.values()) for rid, counts in term_counts.items()}
        average = (sum(lengths.values()) + background[1]) / total if total else 0
        # Compute idf once per term, including its share of a spelling guess.
        term_weights = {}
        for term in terms:
            hits = sum(1 for counts in term_counts.values() if term in counts)
            idf = math.log((total - hits + 0.5) / (hits + 0.5) + 1)
            term_weights[term] = idf * guess_weights.get(term, 1) if guess_weights else idf
        day_idf = math.log((total + 1) / (len(day_hits) + 0.5)) if day_hits else 0.0
        # A dotted name is also one phrase. Weight each match point by the BM25
        # idf of dotted hits, capped at a single title term even on multi-name queries.
        if dotted_scores:
            hits = sum(bool(score) for score in dotted_scores.values())
            dotted_idf = math.log((total + 1) / (hits + 0.5))
        today_iso = str(today)[:10] if today else date.today().isoformat()
        weighted = []
        due_ids = set()
        # Equal BM25 contributions can occur in different orders. Preserve the tie
        # across hash seeds on Python 3.11 without rounding distinct scores.
        sum_terms = math.fsum if due_tiebreak else sum
        for _, record in ranked:
            counts = term_counts[record["id"]]
            norm = self.BM25_K1 * (1 - self.BM25_B + self.BM25_B * (lengths[record["id"]] / average if average else 0))
            weight = sum_terms(term_weights[term] * counts[term] * (self.BM25_K1 + 1) / (counts[term] + norm)
                               for term in terms if counts.get(term))
            if record["id"] in day_hits:
                weight += day_idf
            if factors and record["id"] in factors:
                weight *= factors[record["id"]]
            if link_terms:
                weight *= _link_weight(counts.keys() & terms, link_terms)
            if dotted_scores:
                weight += min(self.NAME_MATCH_WEIGHT, dotted_idf * dotted_scores.get(record["id"], 0))
            if name_scores and record["id"] in name_scores:
                weight += self.NAME_MATCH_WEIGHT * name_scores[record["id"]]
            if record["id"] not in task_field_matches_only and is_due_task(record, today_iso):
                if due_tiebreak:
                    due_ids.add(record["id"])
                else:
                    weight += self.DUE_BONUS
            elif allowed_statuses is None and _is_closed_task(record):
                weight -= self.CLOSED_TASK_PENALTY
            weighted.append((weight, record))
        return self._by_weight(weighted, due_ids)

    # Unscoped explicit lookups (`vesper.py context` without --project, which passes
    # explicit=True; not strict, not a snapshot) can opt into two extra rules in the runtime
    # retrieval.json (preferences). Both are off by default; scoped (--project)
    # queries, the strict hook path, companion retrieval, the advisor pools and plain
    # retrieve()/candidates() calls never use them.
    # Admission ("unscoped_min_shared": 2): a multiword query needs two shared query words,
    # the same gate as the strict hook path, so a question that shares one common word with
    # some note ("password", "recipe") abstains instead of returning that note. A full name
    # match or a word naming the record's own project still admits it alone; one-word
    # queries keep their single shared word, and a typo fix counts for the word it fixes.
    # Dominant project ("unscoped_dominant_weight": 0 < w < 1): when one project owns more
    # than DOMINANT_PROJECT_SHARE of the eligible records (in an index of at least
    # DOMINANT_PROJECT_MIN_RECORDS), the BM25 part of its records' weights is multiplied by
    # w, so a large course or archive project cannot fill every unscoped top-5 by volume
    # alone. Nothing is removed. The demotion is skipped when a query word names that
    # project (its id, or the name of a folder mapped to it in .vesper-projects.json).
    # Why opt-in (#532): on one 698-note vault whose course project held 83 % of the notes,
    # w = 0.25 raised English top-1 from 14 to 16 of 20 but lowered top-3 from 18 to 17, and
    # admission cost one later-read note its top-5 place (8 -> 7). On the repository's
    # frozen fixtures queried through this path, demotion lowers recall whenever the answers
    # live inside the dominant project, at every w from 0.25 to 0.9, and admission drops one
    # expected decision note while it cuts everyday/agent-command noise from 12 and 13 to
    # 5 and 4 of 15.
    DOMINANT_PROJECT_SHARE = 0.5
    DOMINANT_PROJECT_MIN_RECORDS = 20

    def _unscoped_settings(self):
        """(min_shared, dominant_weight) from the runtime retrieval.json; (1, 1.0) is off."""
        try:
            if _MODULE_DIR not in sys.path:
                sys.path.insert(0, _MODULE_DIR)
            from vesper.passage import unscoped_settings
        except ImportError:
            return 1, 1.0
        value = unscoped_settings(self.state_dir)
        return value["min_shared"], value["dominant_weight"]

    def _record_projects(self, records):
        """Project of every record (scope file folders included) and the words naming each project."""
        try:
            scopes = read_project_scopes(self.vault_root)
        except ValueError:
            scopes = None  # an invalid scope file is reported by scoped queries and doctor
        owners, names = {}, {}
        for record in records:
            owner = record_scope(record, scopes) if scopes else record.get("project")
            if isinstance(owner, str) and owner.strip():
                owners[record["id"]] = owner
                names.setdefault(owner, set()).update(_tokens(owner))
        for folder, owner in (scopes or {}).get("folders", ()):
            names.setdefault(owner, set()).update(_tokens(folder.rsplit("/", 1)[-1]))
        return owners, names

    def _unscoped_rules(self, ranked, terms, typo_fixes, vocabularies, eligible, name_scores,
                        min_shared, dominant_weight):
        """Opt-in admission and dominant-project factors for unscoped explicit lookups (see above).

        terms are the query's own words; typo_fixes maps a misspelled word to the vocabulary
        words searched for it, which count once, for that word. Returns (ranked, factors).
        """
        owners, names = self._record_projects(eligible)
        if min_shared > 1:
            needed = min(min_shared, len(terms))
            groups = [typo_fixes.get(term, set()) | {term} for term in terms]
            # A full name match (#354) or a word naming the record's own project is enough
            # evidence on its own: "tavla oyunu ne durumda" must still reach the tavla notes.
            ranked = [(score, record) for score, record in ranked
                      if sum(1 for group in groups if group & vocabularies[record["id"]]) >= needed or
                      record["id"] in name_scores or terms & names.get(owners.get(record["id"]), set())]
        if dominant_weight >= 1 or not ranked or len(eligible) < self.DOMINANT_PROJECT_MIN_RECORDS:
            return ranked, None
        counts = Counter(owners.values())
        dominant = {owner for owner, count in counts.items()
                    if count > self.DOMINANT_PROJECT_SHARE * len(eligible) and not (terms & names[owner])}
        factors = {record["id"]: dominant_weight for _, record in ranked if owners.get(record["id"]) in dominant}
        return ranked, factors or None

    # Strict automatic context: multiword queries need two shared words so that an incidental
    # common word cannot pull an unrelated note into the prompt. One-word queries use a
    # separate weight floor and still reject weak matches. Weight = sum of relative idf over
    # shared terms, divided by log(10 + note vocabulary size). Relative idf (idf / idf of a
    # term seen in exactly one note) keeps the scale independent of vault size, so the
    # threshold works for a 20-note vault and a 300-note vault alike.
    # Calibration (real vault, 265 notes, 16 prompts): irrelevant prompts scored 0.19-0.37,
    # relevant 0.33-1.21; 0.30 silenced 6/7 irrelevant and kept 7/7 relevant.
    STRICT_MIN_SHARED = 2
    STRICT_MIN_WEIGHT = 0.30
    # A single query term cannot meet the two-term gate; still exclude incidental long-note hits.
    STRICT_SINGLE_TERM_MIN_WEIGHT = 0.20
    STRICT_EXCLUDE = ("daily/",)  # session logs are records, not knowledge; they match everything

    # Per-turn strict context ranks Markdown passages instead of whole notes and delivers the
    # matching block (#83, vesper.passage). An empty passage result is an answer.
    STRICT_PASSAGES = True

    def _query_records(self, project):
        """Avoid decoding unrelated payloads in a simple project.

        A certified flat map excludes cross-project supersession. Mapped
        folders, older databases and arbitrary ingests retain the full path.
        SQL only narrows candidates; _eligible rechecks every actual grant.
        """
        if isinstance(project, str) and project and read_project_scopes(self.vault_root) is None:
            from vesper.learning import _verified_map
            with self._connect() as db:
                db.execute("BEGIN")
                if _verified_map(db) == "independent":
                    try:
                        rows = db.execute(
                            "SELECT payload FROM records WHERE json_extract(payload,'$.project')=? "
                            "OR json_type(payload,'$.workspace_readers') IS NOT NULL ORDER BY id", (project,))
                        result = []
                        for payload, in rows:
                            _check_deadline()
                            result.append(json.loads(payload))
                        return result
                    except sqlite3.OperationalError:
                        pass  # Older SQLite without JSON functions.
        return self._records()

    def _records(self):
        with self._connect() as db:
            rows = []
            for row in db.execute("SELECT payload FROM records ORDER BY id"):
                _check_deadline()
                rows.append(json.loads(row[0]))
            return rows

    @staticmethod
    def _homepage_dependent(records):
        """True when _homepage_policy resolves these records against the full index."""
        return any(r.get('workspace_homepage') is True or '<!-- vesper-field:' in r.get('text', '')
                   or '<!-- vesper-homepage-create:' in r.get('text', '') for r in records)

    def _homepage_policy(self, records, available=None):
        # Import only for this opt-in format; ordinary vault retrieval stays unchanged.
        if not self._homepage_dependent(records):
            return records
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        from vesper.homepages import project_records
        return project_records(self, records, self._records() if available is None else available)

    def _eligible(self, audience="internal", project=None, rejected_only=False, records=None, max_read=None):
        """Visibility, trust, project and source-freshness gates shared by every retrieval path.

        rejected_only inverts the rejection gate alone, for rejected_matches: the same
        scope applies to history that is looked up but never delivered. records lets a
        caller narrow the returned set. Homepage dependencies are resolved against
        the full index, never just that subset. Ordinary subsets need no table scan.
        max_read bounds the bytes the freshness gate reads in total; past it the gate
        raises ReadBudgetExceeded instead of returning a partial answer.
        """
        if audience not in ("public", "internal", "private"):
            raise ValueError("invalid audience")
        if records is None:
            records = self._records()
            records = self._homepage_policy(records, records)
        else:
            records = self._homepage_policy(records)
        allowed = {"public"} if audience == "public" else {"public", "internal"} if audience == "internal" else {"public", "internal", "private"}
        # Read only for an explicit project: the per-turn hook path passes none.
        scopes = read_project_scopes(self.vault_root) if project is not None else None
        eligible = []
        stale_count = 0
        remaining = max_read
        stat_cache = None
        cache_dirty = False
        safe_dirs = None
        if remaining is None:
            try:
                from vesper.fastpath import load_stat_cache
                stat_cache = load_stat_cache(self.state_dir)
                safe_dirs = {}
            except Exception:
                stat_cache = None
        for record in records:
            _check_deadline()
            # Old indexes can still hold these notes until the next sync. Never deliver them.
            if sensitive_source(record.get("source")):
                continue
            if effective_visibility(record) not in allowed or _untrusted(record) or _rejected_inference(record) != rejected_only:
                continue
            if project is not None:
                if scopes is None:
                    if record.get("project") != project and not workspace_read_grant(record, project, scopes):
                        continue
                else:
                    scope = record_scope(record, scopes)
                    if (scope != project and not (scope is None and scopes["shared_unscoped"])
                            and not workspace_read_grant(record, project, scopes)):
                        continue
            src = record.get("source")
            expected_sha = record.get("source_sha256")
            if (stat_cache is not None and isinstance(src, str) and src and expected_sha
                    and os.name == "posix" and not src.startswith("/") and "\\" not in src
                    and not {"", ".", ".."}.intersection(src.split("/"))):
                cached = stat_cache.get(src)
                if isinstance(cached, list) and len(cached) == 5:
                    parent_key = src.rsplit("/", 1)[0] if "/" in src else ""
                    dir_ok = safe_dirs.get(parent_key)
                    if dir_ok is None:
                        pdir = (self.vault_root / parent_key) if parent_key else self.vault_root
                        try:
                            cur = str(pdir)
                            redirected = False
                            while (par := os.path.dirname(cur)) != cur:
                                if _path_redirected(cur):
                                    redirected = True
                                    break
                                cur = par
                            dir_ok = (not redirected) and pdir.resolve().is_relative_to(self.vault_root)
                        except (OSError, ValueError):
                            dir_ok = False
                        safe_dirs[parent_key] = dir_ok
                    if dir_ok:
                        try:
                            st = os.lstat(self.vault_root / src)
                            if (stat.S_ISREG(st.st_mode)
                                    and cached[0] == st.st_mtime_ns
                                    and cached[1] == st.st_size
                                    and cached[2] == expected_sha
                                    and cached[3] == st.st_ctime_ns
                                    and cached[4] == st.st_ino):
                                eligible.append(record)
                                continue
                        except OSError:
                            stale_count += 1
                            continue
            try:
                self._source(src)
                path = self.vault_root / src
                if remaining is None:
                    st = os.lstat(path) if stat_cache is not None else None
                    raw = path.read_bytes()
                else:
                    st = None
                    with open(path, "rb") as handle:
                        raw = handle.read(remaining + 1)
                    remaining -= len(raw)
                    if remaining < 0:
                        raise ReadBudgetExceeded
                actual = hashlib.sha256(raw).hexdigest()
                if actual != expected_sha:
                    stale_count += 1
                    continue
                if stat_cache is not None and st is not None and isinstance(src, str) and stat.S_ISREG(st.st_mode):
                    stat_cache[src] = [st.st_mtime_ns, st.st_size, actual, st.st_ctime_ns, st.st_ino]
                    cache_dirty = True
            except (ValueError, OSError):
                stale_count += 1
                continue
            eligible.append(record)
        if cache_dirty and not self.read_only and stat_cache is not None:
            try:
                from vesper.fastpath import save_stat_cache
                save_stat_cache(self.state_dir, stat_cache)
            except Exception:
                pass
        return eligible, stale_count

    def _superseded_ids(self, records=None):
        """Ids retired by any trusted record, not only by the ones this reader may see (#201)."""
        if records is None:
            records = self._records()
        # Common case: there is no edge to resolve. Avoid constructing path/name
        # maps or rechecking trust for the entire vault. Even one hidden or stale
        # replacement needs the complete graph, including all ambiguity checks.
        if isinstance(records, (list, tuple)) and not any(
                isinstance(row, dict) and row.get("supersedes") for row in records):
            return set()
        return resolve_supersedes(records)[0]

    def _retrieve(self, query, project=None, audience="internal", statuses=None, limit=5, budget_chars=8000, snapshot=False, strict=False, candidate_only=False, today=None, explicit=False, share="top", list_mode=False, also=None, near_name=False, term_dictionary=False, _verified=None, due_tiebreak=False):
        if audience not in ("public", "internal", "private"):
            raise ValueError("invalid audience")
        if (not isinstance(query, str) or type(limit) is not int or limit < 0
                or type(budget_chars) is not int or budget_chars < 0 or type(list_mode) is not bool):
            raise ValueError("invalid query or budget")
        if share not in CONTEXT_SHARE_MODES:
            raise ValueError("share must be 'top' or 'balanced'")
        if also is not None and (not explicit or strict or snapshot or candidate_only
                                 or not isinstance(also, str) or not also.strip()):
            raise ValueError("also requires a nonempty alternate for explicit local context")
        if term_dictionary and (type(term_dictionary) is not bool or not explicit or strict or snapshot):
            raise ValueError("term_dictionary requires explicit non-strict local context")
        _check_deadline()
        if _verified is None:
            records = self._query_records(project)
            eligible, stale_count = self._eligible(audience, project, records=records)
            superseded = self._superseded_ids(records)
        else:
            eligible, stale_count, superseded = _verified
        allowed_statuses = _allowed_statuses(statuses)
        if strict:
            try:
                if _MODULE_DIR not in sys.path:
                    sys.path.insert(0, _MODULE_DIR)
                from vesper.passage import _matches_keep, _path_key, settings
            except ImportError:
                # Without the exclusion policy, strict fallback must not deliver sources.
                return [] if candidate_only else pack_context([], limit, budget_chars, stale_count, list_mode=list_mode)
            _settings = settings(self.state_dir)
            prefixes = tuple(_path_key(prefix) for prefix in _settings["exclude"])
            strict_keep_prefixes = _settings.get("strict_keep", ())
            eligible = [record for record in eligible
                        if not _path_key(str(record.get("source", ""))).startswith("receipts/")
                        and (not _path_key(str(record.get("source", ""))).startswith(prefixes)
                             or _matches_keep(_path_key(str(record.get("source", ""))), strict_keep_prefixes))]
        screen_task_fields = False
        redact_task_fields = None
        if explicit and not strict and not snapshot:
            try:
                from vesper.preferences import read as read_preferences
                screen_task_fields = read_preferences(self.vault_root)["secret_filter"]
                if screen_task_fields:
                    from vesper.secrets import redact as redact_task_fields
            except (ImportError, OSError, ValueError):
                # Standalone readers and invalid settings cannot safely expose these fields.
                screen_task_fields = True
        scanned = []
        for record in eligible:
            _check_deadline()
            if record["id"] in superseded:
                continue
            if not _status_allowed(record, allowed_statuses):
                continue
            if strict:
                source = str(record.get("source", ""))
                key = _path_key(source)
                if source.startswith(self.STRICT_EXCLUDE) and not _matches_keep(key, strict_keep_prefixes):
                    continue
            if screen_task_fields and _is_task(record):
                # Hand-edited Markdown can carry unscreened metadata in an existing index.
                record = dict(record)
                for key in TASK_SEARCH_FIELDS:
                    if redact_task_fields is None:
                        record.pop(key, None)
                    elif isinstance(record.get(key), str):
                        record[key] = redact_task_fields(record[key], self.state_dir, preserve_status=True)[0]
            scanned.append(record)
        multi = also is not None and also != query
        if multi and today is None:
            today = date.today()
        dictation = _dictation_aliases(self.vault_root) if explicit and not strict else {}
        # Opt-in per call (the `context` command only); hooks, Jev and plain retrieve never pass it.
        # Not with --also: interleaving two rankings would put synonym-only notes between direct ones.
        dictionary = _term_dictionary(eligible, superseded) if term_dictionary and not multi else []
        primary_query = query
        ranked, terms, cache, primary_typos = self._rank_query(query, project, eligible, scanned, allowed_statuses,
                                                strict, snapshot, explicit, today, None, stable_sum=multi, near_name=near_name, dictation=dictation, dictionary=dictionary,
                                                due_tiebreak=due_tiebreak)
        if multi:
            alternate, other_terms, cache, alternate_typos = self._rank_query(also, project, eligible, scanned, allowed_statuses,
                                                             strict, snapshot, explicit, today, cache, stable_sum=True, near_name=near_name, dictation=dictation, dictionary=dictionary)
            ranked, query, terms = _interleave_rankings((ranked, query, terms), (alternate, also, other_terms))
        if cache is not None and not self.read_only:
            cache.save()
        if candidate_only:
            return [record for _, record in ranked[:limit]]
        if list_mode:
            scored = [dict(record, score=round(float(weight), 3)) for weight, record in ranked]
            result = pack_list_context(scored, limit=limit, budget_chars=budget_chars, stale_count=stale_count,
                                       query=query, project=project, terms=terms)
        else:
            result = pack_context([record for _, record in ranked], limit, budget_chars, stale_count,
                                  query=query, project=project, share=share,
                                  scores=[score for score, _ in ranked])
        diagnostics = [(primary_query, primary_typos, "corrected_terms")]
        if multi:
            diagnostics.append((also, alternate_typos, "also_corrected_terms"))
        for wording, evidence, key in diagnostics:
            if evidence:
                delivered = [r for r in result["records"] if not multi or query[r["id"]] == wording]
                methods = evidence[3]
                corrections = _delivered_typo_corrections(wording, delivered, *evidence[:3])
                if corrections:
                    result[key] = corrections
                    explained = [{"from": word, "to": target, "by": methods[_stem(word)]}
                                 for word, target in corrections.items() if _stem(word) in methods]
                    if explained:
                        result["also_query_corrections" if key.startswith("also_") else "query_corrections"] = explained
        return result

    def _rank_query(self, query, project, eligible, scanned, allowed_statuses, strict, snapshot,
                    explicit, today, count_cache, *, stable_sum, near_name=False, dictation=None, dictionary=(),
                    due_tiebreak=False):
        names = set()
        if explicit and (near_name or dictation):
            for record in scanned:
                aliases = record.get('aliases', [])
                aliases = aliases[:32] if isinstance(aliases, list) else []
                parts = [_list_title(record), *(a[:160] for a in aliases if isinstance(a, str))]
                names.update(re.findall(r'[a-z]+', _fold(' '.join(parts))))
        mapped = {}
        if explicit and dictation:
            # User mappings are literal token replacements even for short/known words.
            # Only names from the eligible source pool can become search targets.
            def substitute(match):
                word = _fold(match[0])
                target = dictation.get(word)
                if target in names and word != target:
                    mapped[_stem(word)] = {_stem(target)}
                    return target
                return match[0]
            query = re.sub(r'\w+', substitute, query)
        query_tokens = (_explicit_query_tokens(query) if explicit and not strict and not snapshot
                        else _tokens(query))
        project_tokens = _tokens(project or "")
        terms = query_tokens - STOPWORDS - project_tokens
        scoped_listing = project is not None and bool(query_tokens & project_tokens) and not (query_tokens - STOPWORDS - project_tokens)
        if strict:
            terms, compounds = _query_compounds(query, _strict_terms(_strict_query_tokens(query) - STOPWORDS - project_tokens))
            if not terms and not scoped_listing and not snapshot:
                return [], terms, count_cache, None
        else:
            terms, compounds = _query_compounds(query, terms, prefer_topic=explicit)
        ranked = []
        vocabularies = {}
        term_counts = {}
        task_counts_without_fields = {}
        name_scores = {}
        methods = {}
        from vesper.search_index import narrow, search_text
        background = (0, 0)
        if (explicit and not strict and not snapshot and not compounds and not dictionary
                and not near_name and not dictation and not any(_short_root(term) for term in terms)):
            scanned, background = narrow(self, scanned, terms)
        if terms and count_cache is None:
            count_cache = _CountCache(self.state_dir)
        for record in scanned:
            _check_deadline()
            name_score = self._name_match_score(record, terms)
            counts = count_cache.counts(search_text(record, bool(name_score))) if terms else Counter()
            if terms and explicit and not strict and not snapshot and _is_task(record):
                fields = " ".join(record[key] for key in TASK_SEARCH_FIELDS
                                  if isinstance(record.get(key), str))
                if fields.strip():
                    # A new metadata-only hit can earn lexical weight but must not jump to the
                    # top of an unrelated search just because the task is overdue.
                    task_counts_without_fields[record["id"]] = counts.copy()
                    counts.update(count_cache.counts(fields))
            for stopword in STOPWORDS & counts.keys():
                del counts[stopword]
            term_counts[record["id"]] = counts
            if name_score:
                name_scores[record["id"]] = name_score
        # Root use is counted over every scanned note, so the counts are final only after the scan.
        _fold_query_roots(term_counts.values(), terms, STOPWORDS | project_tokens, compounds,
                          related_counts=task_counts_without_fields.values())
        for record in scanned:
            vocabulary = set(term_counts[record["id"]])
            vocabularies[record["id"]] = vocabulary
            score = len(terms & vocabulary)
            if score or record["id"] in name_scores or scoped_listing or snapshot:
                ranked.append((score, record))
        # Typo tolerance: a query word that appears in no record ("zmaan", "anketii") also
        # searches its closest vocabulary words, so misspelled prompts still reach the note.
        # Strict mode stays exact so automatic injection never widens on a guess.
        query_terms, typo_fixes = terms, {}
        fixes = set()
        missing = {term for term in terms if len(term) >= 4 and not term.isdigit()}
        if missing and not strict:
            known = set().union(*vocabularies.values()) if vocabularies else set()
            for term in missing - known:
                # Only swapped, missing or extra letters count as typos; a substituted letter makes
                # another word (kural/kurul), so the letter counts may differ by at most one.
                letters = Counter(term)
                typo_fixes[term] = {word for word in difflib.get_close_matches(term, known, n=3, cutoff=0.75)
                                    if sum(((letters - Counter(word)) + (Counter(word) - letters)).values()) <= 1}
                if explicit and near_name:
                    raw_words = {word for word in re.findall(r'[a-z]+', _fold(query)) if _stem(word) == term}
                    if len(raw_words) == 1:
                        raw_word = next(iter(raw_words))
                        expansion = _name_expansion(raw_word, names)
                        if expansion is not None:
                            typo_fixes[term], methods[term] = expansion
                fixes.update(typo_fixes[term])
            fixes -= terms
            if fixes:
                terms = terms | fixes
                seen = {record["id"] for _, record in ranked}
                ranked = [(len(terms & vocabularies[record["id"]]), record) for _, record in ranked]
                ranked += [(len(terms & vocabularies[record["id"]]), record) for record in scanned
                           if record["id"] not in seen
                           and terms & vocabularies[record["id"]]]
        synonyms = {}
        expanded = _dictionary_expansion(dictionary, query_terms, synonyms) - fixes if dictionary else set()
        topic, link_terms = _link_topic(query, query_terms) if (strict or explicit) and not snapshot else (query, ())
        # A host in a pasted link is not a request for a same-named note.
        # Admission and field-only checks still use the original names.
        rank_names = name_scores
        if link_terms and name_scores:
            prose_terms = query_terms - link_terms
            rank_names = {r["id"]: self._name_match_score(r, prose_terms)
                          for _, r in ranked if r["id"] in name_scores}
        if strict and not snapshot:
            ranked = self._strict_rank(ranked, terms, vocabularies, name_scores=rank_names, link_terms=link_terms,
                                       today=today, allowed_statuses=allowed_statuses)
        else:
            factors = None
            min_shared = 1
            topic_search = explicit and not snapshot and bool(query_terms)
            due_tiebreak = due_tiebreak or topic_search
            if topic_search and project is None:
                min_shared, dominant_weight = self._unscoped_settings()
                if min_shared > 1 or dominant_weight < 1:
                    ranked, factors = self._unscoped_rules(ranked, query_terms, typo_fixes, vocabularies, eligible,
                                                           name_scores, min_shared, dominant_weight)
            field_only = {rid for rid, baseline in task_counts_without_fields.items()
                          if not scoped_listing and rid not in name_scores and not terms.intersection(baseline)}
            if topic_search and rank_names and not fixes:
                details = _detail_terms(query_terms - link_terms)
                if len(details) >= 3:
                    matches = {r["id"]: len(details & vocabularies[r["id"]]) for _, r in ranked
                               if allowed_statuses is not None or not _is_closed_task(r)}
                    rank_names = _specific_names(rank_names, matches, len(details))
            dotted_scores = None
            if topic_search and "." in topic:
                try:
                    from vesper.passage import dotted_record_scores
                except ImportError:
                    pass  # Standalone runtimes retain ordinary BM25.
                else:
                    dotted_scores = dotted_record_scores(topic, ranked)
            # Date and spelling weights apply only to candidates already admitted.
            guesses = _guess_weights(typo_fixes, fixes) if topic_search and fixes else None
            days = _named_day_hits(topic, ranked) if topic_search else frozenset()
            ranked = self._weighted_rank(ranked, sorted(terms) if stable_sum else terms,
                                         term_counts, name_scores=rank_names,
                                         today=today, allowed_statuses=allowed_statuses, factors=factors,
                                         task_field_matches_only=field_only, due_tiebreak=due_tiebreak,
                                         link_terms=link_terms, dotted_scores=dotted_scores,
                                         guess_weights=guesses, day_hits=days, background=background)
            if expanded:
                # Synonym-only notes never outrank or reorder a direct match: they follow it.
                direct = {record["id"] for _, record in ranked}
                extra = [(len(expanded & vocabularies[record["id"]]), record) for record in scanned
                         if record["id"] not in direct and record.get("source") != TERM_DICTIONARY_SOURCE
                         and expanded & vocabularies[record["id"]]]
                if min_shared > 1:
                    # The opt-in admission holds here too: a synonym counts once, for the query
                    # word it stands for, like a typo fix, never as a second shared word.
                    stands_for = {term: typo_fixes.get(term, set()) | synonyms.get(term, set())
                                  for term in query_terms}
                    extra, _ = self._unscoped_rules(extra, query_terms, stands_for, vocabularies, eligible,
                                                    name_scores, min_shared, 1.0)
                # A synonym hit only in task fields earns no overdue boost, as for direct words (#1382).
                extra_field_only = {rid for rid, baseline in task_counts_without_fields.items()
                                    if not expanded.intersection(baseline)}
                extra = self._weighted_rank(extra, sorted(expanded), term_counts, today=today,
                                            allowed_statuses=allowed_statuses,
                                            task_field_matches_only=extra_field_only, due_tiebreak=due_tiebreak)
                # Strictly below the last direct score, so no later tie-break can move one ahead of it.
                ceiling = math.nextafter(ranked[-1][0], -math.inf) if ranked else math.inf
                ranked += [(min(weight, ceiling), record) for weight, record in extra]
                # Excerpt terms per record: a direct match keeps the excerpt of the words it matched,
                # only a synonym-only note centers its excerpt on the synonyms.
                wide = terms | expanded
                terms = {record["id"]: terms if record["id"] in direct else wide for _, record in ranked}
        if mapped:
            typo_fixes.update(mapped)
            for source, targets in mapped.items():
                fixes.update(targets)
                methods[source] = 'dictation'
        evidence = (typo_fixes, fixes, vocabularies, methods) if explicit and fixes else None
        return ranked, terms, count_cache, evidence
def context_workspaces(vault, query):
    """Resolve implicit Workspace scoping for a natural-language context query.

    Returns (project, named_workspaces): one active Workspace scopes to it;
    multiple active Workspaces stay unscoped (project=None) and return every
    matched ID so callers can report them without failing the query (#956).
    """
    vault = Path(vault)
    files = (vault / ".vesper-workspaces.json", vault / ".vesper-projects.json")
    if not any(path.exists() or path.is_symlink() for path in files):
        return None, []
    from vesper.workspaces import matching_workspace_ids
    named = matching_workspace_ids(vault, query)
    if len(named) == 1:
        return named[0], named
    return None, named
def context_project(vault, query):
    return context_workspaces(vault, query)[0]
def shared_context(store, harness, query, **kwargs):
    """All supported harnesses call the same source-backed retrieval function."""
    if harness not in HARNESSES:
        raise ValueError("unsupported harness")
    return store.retrieve(query, **kwargs)