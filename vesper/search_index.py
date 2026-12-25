"""Optional, disposable term postings for the explicit local search path.

Postings narrow lexical work only after live eligibility checks. Records missing
from the index, including notes edited since warming, still use normal ranking.
"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from vesper.core_text import (
    STOPWORDS, _CountCache, _NAME_SEPARATORS, _STOCK_RULE_HEADING,
    _STOCK_RULE_TITLE_TERMS, _counts_version, _fold, _is_task, _json,
    _name_candidates, _tokens,
)


def search_text(record, include_filename=False):
    """Keep the query-dependent filename bonus separate from the base counts."""
    aliases = record.get("aliases", [])
    alias_text = " ".join(a[:160] for a in aliases[:32] if isinstance(a, str)) if isinstance(aliases, list) else ""
    stem = Path(record["source"]).stem
    title = str(record.get("title", ""))
    words = _tokens(title)
    if words and words <= _STOCK_RULE_TITLE_TERMS:
        title = ""
    body = record["text"]
    if _fold(stem) in ("kural", "kurallar"):
        body = _STOCK_RULE_HEADING.sub("", body)
    filename = stem.replace("-", " ").replace("_", " ") if include_filename else ""
    return " ".join((body, _json(record["facts"]), title, alias_text, filename))


def ensure_schema(db):
    # Create before sync certifies its schema generation. Never create tables from a reader.
    db.execute("CREATE TABLE IF NOT EXISTS search_docs("
               "id TEXT PRIMARY KEY, fingerprint BLOB NOT NULL, length INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS search_terms("
               "term TEXT NOT NULL, id TEXT NOT NULL, body INTEGER NOT NULL, "
               "PRIMARY KEY(term,id)) WITHOUT ROWID")
    db.execute("CREATE INDEX IF NOT EXISTS search_terms_doc ON search_terms(id)")


def _fingerprint(row):
    # Includes text, aliases, derived homepage fields, and canonical frontmatter.
    return hashlib.sha256(_json(row).encode("utf-8")).digest()


def _version():
    return "1:" + _counts_version()


def invalidate(db, ids):
    if ids:
        params = [(key,) for key in ids]
        db.executemany("DELETE FROM search_terms WHERE id=?", params)
        db.executemany("DELETE FROM search_docs WHERE id=?", params)


def warm(store):
    """Build postings only for normally readable sources; tasks use live field screening."""
    store._require_writable()
    version = _version()
    with store._connect() as db:
        db.execute("BEGIN")
        generation = db.execute("SELECT max(sequence) FROM events").fetchone()
        previous = db.execute("SELECT value FROM metadata WHERE key='search_version'").fetchone()
        existing = dict(db.execute("SELECT id, fingerprint FROM search_docs"))
    cache = _CountCache(store.state_dir)
    records, _ = store._eligible("internal")
    keep = set()
    updates = []
    for record in records:
        if _is_task(record):
            continue
        key = record["id"]
        keep.add(key)
        fingerprint = _fingerprint(record)
        counts = cache.counts(search_text(record))
        if previous == (version,) and existing.get(key) == fingerprint:
            continue
        body = counts.keys() - STOPWORDS
        names = set()
        for name in _name_candidates(record):
            names.update(_tokens(name.translate(_NAME_SEPARATORS)) - STOPWORDS)
        length = sum(counts[word] for word in body)
        updates.append((key, fingerprint, length, body, names - body))
    # Do not hold the SQLite write lock while tokenising the corpus.
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT max(sequence) FROM events").fetchone() != generation:
            return {"status": "pending"}
        invalidate(db, (existing.keys() - keep) | {item[0] for item in updates})
        for key, fingerprint, length, body, names in updates:
            db.execute("INSERT INTO search_docs VALUES (?,?,?)", (key, fingerprint, length))
            db.executemany("INSERT INTO search_terms VALUES (?,?,?)",
                           ((word, key, flag) for words, flag in ((body, 1), (names, 0)) for word in words))
        db.execute("INSERT OR REPLACE INTO metadata VALUES ('search_version',?)", (version,))
        # Publish before releasing the generation guard. A withdrawal must
        # never finish and then have its counts restored by an older warmup.
        cache.save()
    return {"status": "complete", "records": len(keep), "updated": len(updates)}


def narrow(store, records, terms):
    """Keep all name/body candidates, plus any unknown rows. Preserve BM25 corpus stats.

    Only exact query forms are admitted here. Spelling expansion needs the whole
    vocabulary, so an absent term in this *eligible* set selects the original path.
    """
    if not terms or len(terms) > 32 or len(records) < 32:
        return records, (0, 0)
    try:
        with store._connect() as db:
            db.execute("BEGIN")
            version = db.execute("SELECT value FROM metadata WHERE key='search_version'").fetchone()
            if version != (_version(),):
                return records, (0, 0)
            marks = ",".join("?" * len(terms))
            # Frequent terms gain little from pruning. Avoid allocating
            # per-hit sets or reading the document table for the broad case.
            if db.execute(f"SELECT count(*) FROM search_terms WHERE term IN ({marks})",
                          tuple(terms)).fetchone()[0] > len(records) // 2:
                return records, (0, 0)
            hits = {}
            for key, term, body in db.execute(
                    f"SELECT id,term,body FROM search_terms WHERE term IN ({marks})", tuple(terms)):
                matched = hits.setdefault(key, set())
                if body:
                    matched.add(term)
            if not hits:
                return records, (0, 0)
            docs = {key: (digest, length) for key, digest, length in db.execute(
                "SELECT id,fingerprint,length FROM search_docs")}
    except (OSError, sqlite3.Error):
        return records, (0, 0)
    selected, found, length_sum = [], set(), 0
    for row in records:
        key = row["id"]
        entry = docs.get(key)
        if entry is None or entry[0] != _fingerprint(row):
            selected.append(row)
        elif key in hits:
            found.update(hits[key])
            selected.append(row)
        else:
            length_sum += entry[1]
    if not terms <= found:
        return records, (0, 0)
    return selected, (len(records) - len(selected), length_sum)
