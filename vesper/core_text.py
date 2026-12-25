"""Local, source-backed memory foundation. No model or network dependencies."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from itertools import chain, zip_longest
import functools
import difflib
import hashlib
import json
import math
import os
from pathlib import Path
import posixpath
import re
import sqlite3
import stat
import sys
import tempfile
import time
import unicodedata
import urllib.parse


# Every supported client. "manual" is accepted for receipts only.
HARNESSES = ("codex", "claude", "antigravity")

RECEIPT_CLIENT_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}", re.ASCII)

# rejected_at grammar: a date, optionally with an RFC 3339-style time.
REJECTED_AT = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?)?", re.ASCII)

# Keep adjacent installed modules importable when this file is loaded by path.
_MODULE_DIR = str(Path(__file__).resolve().parents[1])
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

# Frontmatter keys other tools write instead of updated_at, in precedence order.
RECENCY_ALIASES = ("updated", "modified", "last_modified", "date_modified")

VALID_VISIBILITIES = ("public", "internal", "private")
ALLOWED_REMOTE_SENSITIVITIES = frozenset(("public", "internal", "normal"))
RESTRICTED_SENSITIVITIES = frozenset(("private", "confidential", "restricted", "secret"))
# Revisions are stored as SQLite INTEGER (signed 64-bit) and every edit adds one. The bound
# leaves room for those increments and is also the largest integer JSON readers keep exact.
MAX_REVISION = 2 ** 53 - 1
# Readers decode and walk a stored record recursively, from stacks deeper than the one that
# accepted it, and the JSON decoder's own limit moves with the Python version. A fixed bound,
# far above any real frontmatter, keeps every stored record readable by every reader.
MAX_RECORD_DEPTH = 64
PRIVACY_ALIAS_KEYS = ("private", "gizli")
# A `private`/`gizli` flag is honored unless its value is an explicit no (fail closed):
# `private: 1`, `on`, `y` or `doğru` must not leave the note open. An empty property says nothing.
# Folded spellings: `hayır`/`HAYIR` fold to "hayir", `yanlış`/`YANLIŞ` to "yanliş".
PRIVACY_FALSY_VALUES = ("", "false", "no", "n", "off", "0", "hayir", "yok", "yanlis", "yanli\u015f")
PRIVACY_TAG_KEYS = ("tags", "tag")


def _fold_privacy_token(value):
    """Fold ASCII and Turkish dotted/dotless i for case-insensitive privacy keys/values."""
    if not isinstance(value, str):
        return ""
    stripped = value.strip()
    if stripped.isascii():
        return stripped.casefold()
    text = unicodedata.normalize("NFC", stripped).replace("\u0130", "i").replace("\u0131", "i")
    return unicodedata.normalize("NFC", text.casefold().replace("i\u0307", "i"))


def _is_privacy_truthy(value):
    """True unless the flag is missing or an explicit no; unknown values fail closed (#963)."""
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return _fold_privacy_token(value) not in PRIVACY_FALSY_VALUES
    return True


def _privacy_tag_match(entries):
    items_iter = entries.items() if isinstance(entries, dict) else entries
    for key, value in items_iter:
        if _fold_privacy_token(key) not in PRIVACY_TAG_KEYS:
            continue
        if isinstance(value, str):
            items = [part.strip() for part in value.split(",")] if "," in value else [value.strip()]
        elif isinstance(value, list):
            items = [item.strip() for item in value if isinstance(item, str)]
        else:
            continue
        for item in items:
            token = _fold_privacy_token(item.lstrip("#"))
            if token in PRIVACY_ALIAS_KEYS or token.startswith(("private/", "gizli/")):
                return key, item
    return None


def _privacy_alias_match(entries):
    items_iter = entries.items() if isinstance(entries, dict) else entries
    for key, value in items_iter:
        if _fold_privacy_token(key) in PRIVACY_ALIAS_KEYS and _is_privacy_truthy(value):
            return key
    return None


def normalize_privacy_metadata(metadata, *, pairs=None):
    """Normalize case-variant visibility keys/values and fail-safe privacy aliases (#963).

    Returns (normalized_dict, warnings, conflict). Unrelated metadata is left untouched;
    no 'visibility' key is added unless a visibility key or privacy-intent alias is present.
    Metadata without such a key or alias, or with one canonical lowercase `visibility`
    and no alias, is returned as the same object: key order and rendered bytes stay as
    released. Every other reinterpretation carries a warning, so sync never changes the
    meaning of a note silently.
    """
    if not isinstance(metadata, dict):
        return metadata, [], False
    entries = list(pairs) if pairs is not None else list(metadata.items())
    vis_entries = [(k, v) for k, v in entries if _fold_privacy_token(k) == "visibility"]
    remote_entries = [(k, v) for k, v in entries if _fold_privacy_token(k) == "remote_allowed"]
    sens_entries = [(k, v) for k, v in entries if _fold_privacy_token(k) == "sensitivity"]
    alias_key = _privacy_alias_match(entries)
    tag_match = _privacy_tag_match(entries)
    canonical_vis = (not vis_entries or (
        len(vis_entries) == 1 and vis_entries[0][0] == "visibility"
        and isinstance(vis_entries[0][1], str) and vis_entries[0][1] in VALID_VISIBILITIES))
    canonical_remote = (not remote_entries or (
        len(remote_entries) == 1 and remote_entries[0][0] == "remote_allowed"
        and type(remote_entries[0][1]) is bool))
    canonical_sens = (not sens_entries or (
        len(sens_entries) == 1 and sens_entries[0][0] == "sensitivity"
        and isinstance(sens_entries[0][1], str)
        and sens_entries[0][1] in (ALLOWED_REMOTE_SENSITIVITIES | RESTRICTED_SENSITIVITIES)))
    if alias_key is None and tag_match is None and canonical_vis and canonical_remote and canonical_sens:
        return metadata, [], False

    warnings = []
    conflict = False
    valid_visibility = None
    has_invalid_visibility = False

    # `final` may legitimately be None (`visibility:` left empty stays invalid), so track presence.
    final, has_final = None, False
    if vis_entries:
        normalized_values = []
        for _, v in vis_entries:
            if isinstance(v, str):
                folded = _fold_privacy_token(v)
                if folded in VALID_VISIBILITIES:
                    normalized_values.append(folded)
                    continue
            has_invalid_visibility = True
            normalized_values.append(v)

        if len(vis_entries) > 1:
            unique_valid = {v for v in normalized_values if isinstance(v, str) and v in VALID_VISIBILITIES}
            key_names = ", ".join(str(k) for k, _ in vis_entries)
            if has_invalid_visibility or len(unique_valid) > 1:
                conflict = True
                valid_visibility = "private"
                has_invalid_visibility = False
                final, has_final = "private", True
                warnings.append(
                    f"conflicting visibility keys ({key_names}); treating note as private "
                    "- keep a single lowercase 'visibility: private' key"
                )
            else:
                valid_visibility = next(iter(unique_valid))
                final, has_final = valid_visibility, True
                warnings.append(
                    f"duplicate visibility keys ({key_names}); using 'visibility: {valid_visibility}' "
                    "- keep a single lowercase 'visibility' key"
                )
        else:
            raw_key, raw_value = vis_entries[0]
            if not has_invalid_visibility:
                valid_visibility = normalized_values[0]
                final, has_final = valid_visibility, True
                if raw_key != "visibility" or raw_value != valid_visibility:
                    # Older releases ignore `Visibility:` and refuse `visibility: Private`;
                    # a rollback would open or drop the note, so name the canonical form.
                    warnings.append(
                        f"non-standard visibility spelling '{raw_key}: {raw_value}'; reading it as "
                        f"'visibility: {valid_visibility}' - write the lowercase 'visibility: {valid_visibility}'"
                    )
            else:
                final, has_final = raw_value, True

    if not has_invalid_visibility and valid_visibility != "private":
        if alias_key is not None:
            final, has_final = "private", True
            warnings.append(
                f"privacy frontmatter alias '{alias_key}' is non-standard; treating note as private "
                "- use 'visibility: private' instead"
            )
        elif tag_match is not None:
            tag_key, tag_val = tag_match
            final, has_final = "private", True
            # Only the root of a nested tag: `private/terapi` would say what the hidden note is
            # about in sync output and hook-health.json, which agents read.
            root, nested, _ = tag_val.partition("/")
            warnings.append(
                f"privacy tag '{root}{'/...' if nested else ''}' in '{tag_key}' is not a visibility gate by itself; "
                "treating note as private - add 'visibility: private'"
            )

    # Normalize case-variant remote_allowed keys/values; most restrictive (False) wins.
    final_remote, has_final_remote = None, False
    if remote_entries:
        bool_values = []
        invalid_remote = False
        for _, rv in remote_entries:
            if type(rv) is bool:
                bool_values.append(rv)
            elif isinstance(rv, str):
                folded_rv = _fold_privacy_token(rv)
                if folded_rv in ("true", "yes", "y", "on", "1", "evet", "dogru", "do\u011fru"):
                    bool_values.append(True)
                elif folded_rv in PRIVACY_FALSY_VALUES:
                    bool_values.append(False)
                else:
                    invalid_remote = True
                    bool_values.append(False)
            elif type(rv) in (int, float) and rv in (0, 1):
                bool_values.append(bool(rv))
            else:
                invalid_remote = True
                bool_values.append(False)
        has_final_remote = True
        if invalid_remote or (False in bool_values and True in bool_values):
            final_remote = False
            conflict = True
            key_names = ", ".join(str(k) for k, _ in remote_entries)
            warnings.append(
                f"conflicting or non-boolean remote_allowed ({key_names}); treating as remote_allowed: false "
                "- keep a single lowercase boolean 'remote_allowed: false' key"
            )
        elif len(remote_entries) > 1:
            final_remote = all(bool_values)
            key_names = ", ".join(str(k) for k, _ in remote_entries)
            warnings.append(
                f"duplicate remote_allowed keys ({key_names}); using 'remote_allowed: {str(final_remote).lower()}' "
                "- keep a single lowercase 'remote_allowed' key"
            )
        else:
            final_remote = bool_values[0]
            raw_rk, raw_rv = remote_entries[0]
            if raw_rk != "remote_allowed" or type(raw_rv) is not bool:
                warnings.append(
                    f"non-standard remote_allowed spelling '{raw_rk}: {raw_rv}'; reading it as "
                    f"'remote_allowed: {str(final_remote).lower()}' - write lowercase boolean 'remote_allowed'"
                )

    # Normalize case-variant sensitivity keys/values; most restrictive value wins.
    final_sens, has_final_sens = None, False
    if sens_entries:
        sens_values = []
        has_restricted = False
        has_unknown = False
        for _, sv in sens_entries:
            if isinstance(sv, str):
                folded_sv = _fold_privacy_token(sv)
                if folded_sv in ALLOWED_REMOTE_SENSITIVITIES:
                    sens_values.append(folded_sv)
                elif folded_sv in RESTRICTED_SENSITIVITIES:
                    sens_values.append(folded_sv)
                    has_restricted = True
                else:
                    sens_values.append("private")
                    has_unknown = True
            else:
                sens_values.append("private")
                has_unknown = True
        has_final_sens = True
        if has_unknown:
            final_sens = "private"
            conflict = True
            key_names = ", ".join(str(k) for k, _ in sens_entries)
            warnings.append(
                f"unknown sensitivity value ({key_names}); treating as 'sensitivity: private' "
                "- use lowercase public, internal, normal, or private"
            )
        elif has_restricted:
            final_sens = next(v for v in sens_values if v in RESTRICTED_SENSITIVITIES)
            if len(set(sens_values)) > 1:
                conflict = True
                key_names = ", ".join(str(k) for k, _ in sens_entries)
                warnings.append(
                    f"conflicting sensitivity keys ({key_names}); treating as 'sensitivity: {final_sens}' "
                    f"- keep a single lowercase 'sensitivity: {final_sens}' key"
                )
            elif len(sens_entries) > 1 or sens_entries[0][0] != "sensitivity" or sens_entries[0][1] != final_sens:
                raw_sk, raw_sv = sens_entries[0]
                warnings.append(
                    f"non-standard sensitivity spelling '{raw_sk}: {raw_sv}'; reading it as "
                    f"'sensitivity: {final_sens}' - write lowercase 'sensitivity: {final_sens}'"
                )
        else:
            unique_allowed = set(sens_values)
            rank_order = ("internal", "normal", "public")
            final_sens = next((v for v in rank_order if v in unique_allowed), sens_values[0])
            if len(sens_entries) > 1:
                key_names = ", ".join(str(k) for k, _ in sens_entries)
                if len(unique_allowed) > 1:
                    conflict = True
                warnings.append(
                    f"duplicate sensitivity keys ({key_names}); using 'sensitivity: {final_sens}' "
                    "- keep a single lowercase 'sensitivity' key"
                )
            elif sens_entries[0][0] != "sensitivity" or sens_entries[0][1] != final_sens:
                raw_sk, raw_sv = sens_entries[0]
                warnings.append(
                    f"non-standard sensitivity spelling '{raw_sk}: {raw_sv}'; reading it as "
                    f"'sensitivity: {final_sens}' - write lowercase 'sensitivity: {final_sens}'"
                )

    # Canonical lowercase keys take the place of the first variant so rewrite order stays stable.
    result = {}
    placed_vis = False
    placed_remote = False
    placed_sens = False
    for key, value in metadata.items():
        folded_key = _fold_privacy_token(key)
        if folded_key == "visibility":
            if not placed_vis and has_final:
                result["visibility"] = final
                placed_vis = True
            continue
        if folded_key == "remote_allowed":
            if not placed_remote and has_final_remote:
                result["remote_allowed"] = final_remote
                placed_remote = True
            continue
        if folded_key == "sensitivity":
            if not placed_sens and has_final_sens:
                result["sensitivity"] = final_sens
                placed_sens = True
            continue
        result[key] = value
    if not placed_vis and has_final:
        result["visibility"] = final
    if not placed_remote and has_final_remote:
        result["remote_allowed"] = final_remote
    if not placed_sens and has_final_sens:
        result["sensitivity"] = final_sens
    return result, warnings, conflict


# A `trust`/`trusted` value that says no: `trusted: no`, `trust: false`, `Trusted: hayır`.
# An empty property says nothing, as for the privacy aliases.
TRUST_DENIED_VALUES = tuple(value for value in PRIVACY_FALSY_VALUES if value)


def _trust_items(value):
    return value if isinstance(value, (list, tuple)) else (value,)


def _trust_denied(value):
    """True for a trust flag that says no; a list says no when any item does."""
    for item in _trust_items(value):
        if item is False or (type(item) in (int, float) and item == 0):
            return True
        if isinstance(item, str) and _fold_privacy_token(item) in TRUST_DENIED_VALUES:
            return True
    return False


def _trust_variant(entries):
    """The first key that marks a note untrusted in any spelling, or None.

    Keys fold like the visibility keys (#963): `Trust: untrusted`, `trust: [untrusted]`,
    `trusted: no`, `untrusted: true` (the ingest server label), `Status: untrusted`.
    """
    for key, value in entries:
        folded = _fold_privacy_token(key)
        if folded in ("trust", "status", "durum", "kind"):
            if any(_marker(item) == "untrusted" for item in _trust_items(value)):
                return key
            if folded == "trust" and _trust_denied(value):
                return key
        elif folded == "trusted" and _trust_denied(value):
            return key
        elif folded == "untrusted" and _is_privacy_truthy(value):
            return key
    return None


def _imported_clip_note(record):
    """True for an imported web-clipper note (`tool`/`arac: web-clipper`).

    Third-party clipped content stays untrusted for its whole life even when a
    note omits an explicit `trust: untrusted` frontmatter key.
    """
    return _marker(record.get("tool")) == "web-clipper" or _marker(record.get("arac")) == "web-clipper"


def normalize_trust_metadata(metadata, *, pairs=None):
    """Fail-closed trust marker: any untrusted spelling becomes a canonical `trust: untrusted`.

    Returns (metadata, warnings). Metadata the released gate already reads as untrusted, or
    with no untrusted signal, comes back as the same object. A non-standard spelling is named
    in a warning, so sync never changes the meaning of a note silently; a Web Clipper card is
    an expected state and gets no warning.
    """
    if not isinstance(metadata, dict) or _untrusted_canonical(metadata):
        return metadata, []
    entries = list(pairs) if pairs is not None else list(metadata.items())
    key = _trust_variant(entries)
    if key is None and not _imported_clip_note(metadata):
        return metadata, []
    warnings = []
    if key is not None:
        value = next((v for k, v in entries if k == key), None)
        shown = f"{key}: {value}" if isinstance(value, (str, bool, int, float)) else key
        warnings.append(f"non-standard trust marker '{shown}'; treating note as untrusted "
                        "- write 'trust: untrusted'")
    # One lowercase `trust` takes the place of the first trust key, as `visibility` does.
    result, placed = {}, False
    for k, v in metadata.items():
        if _fold_privacy_token(k) == "trust":
            if not placed:
                result["trust"] = "untrusted"
                placed = True
            continue
        result[k] = v
    if not placed:
        result["trust"] = "untrusted"
    return result, warnings


def effective_visibility(record):
    """Visibility gate value for an indexed record; narrows stale pre-fix rows fail-closed.

    Never widens an invalid or non-canonical `visibility` value; only narrows a looser
    stored `visibility` to `'private'` if a case-variant visibility key or privacy-intent
    alias is also present on the record.
    """
    if not isinstance(record, dict):
        return None
    vis = record.get("visibility", "internal")
    if vis not in VALID_VISIBILITIES:
        return vis
    if vis == "private":
        return "private"
    for key, value in record.items():
        if key == "visibility":
            continue
        folded = _fold_privacy_token(key)
        if folded == "visibility":
            if not isinstance(value, str) or _fold_privacy_token(value) != vis:
                return "private"
        elif folded in PRIVACY_ALIAS_KEYS and _is_privacy_truthy(value):
            return "private"
    if _privacy_tag_match(record) is not None:
        return "private"
    return vis


def effective_remote_allowed(record):
    """Fail-closed remote-send check for raw notes, stale index rows, and advisor payloads."""
    if not isinstance(record, dict):
        return False
    if effective_visibility(record) not in ("public", "internal"):
        return False
    for key, value in record.items():
        folded = _fold_privacy_token(key)
        if folded == "remote_allowed":
            if value is not True:
                return False
        elif folded == "sensitivity":
            if not isinstance(value, str) or _fold_privacy_token(value) not in ALLOWED_REMOTE_SENSITIVITIES:
                return False
    return True


def agent_sync_warnings(warnings):
    """Sync warnings an agent may read, and how many privacy_frontmatter warnings were held back.

    A privacy_frontmatter warning names a note that only a non-standard spelling keeps private
    (`private: true`, `tags: [private]`), and in Obsidian its path is the note's title. Only
    `sync`, where the user fixes the spelling, names it (#963). Every other output that embeds
    sync warnings (context, recap, history, note/task writes, receipts, doctor) reaches agents
    and carries the count instead, as it never names a `visibility: private` note. Without such
    a warning the list is returned as it was, so those outputs stay as released.

    A privacy_refused warning names a note sync refused because its visibility or trust value
    could not be applied (`visibility: gizli`, a nested `visibility:`): the user most likely
    meant to hide it. It stays in the list, counted and actionable, without its path.
    """
    warnings = list(warnings or [])
    kept = [w for w in warnings if not (isinstance(w, dict) and w.get("kind") == "privacy_frontmatter")]
    withheld = len(warnings) - len(kept)
    kept = [{key: value for key, value in w.items() if key != "source"}
            if isinstance(w, dict) and w.get("kind") == "privacy_refused" else w for w in kept]
    return kept, withheld


def _in_package_container(pinned: str) -> bool:
    """True when a pinned path runs through an MSIX package container."""
    parts = [part.lower() for part in pinned.replace("\\", "/").split("/") if part]
    return "packages" in parts and "localcache" in parts[parts.index("packages") + 1:]


def default_state(vault: Path) -> Path:
    """Keep mutable state outside the vault, separated by canonical vault path."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    key = hashlib.sha256(str(Path(vault).resolve()).encode()).hexdigest()[:16]
    return base / "vesper" / key


def _is_absolute_cross_platform(raw: str) -> bool:
    """True if a path is absolute on any supported platform (Windows or POSIX)."""
    return bool(re.match(r"^([A-Za-z]:[/\\]|[/\\])", raw))


def _resolve_state_path(pinned: Path) -> Path:
    """Validate a pin even when non-strict realpath suppresses invalid-path errors."""
    if "\0" in str(pinned):
        raise ValueError("embedded null character in state path")
    resolved = Path(pinned).expanduser().resolve()
    try:
        resolved.stat()
    except FileNotFoundError:
        pass  # A valid state directory may not have been created yet.
    return resolved


def resolve_state(vault: Path, pinned: Path) -> Path:
    """Resolve a foreign OS/user's conventional default; preserve custom and local pins."""
    expected = default_state(vault).resolve()
    raw = str(pinned)
    if not raw or not raw.strip():
        return expected
    if _in_package_container(raw):
        try:
            resolved = _resolve_state_path(pinned)
            if _is_absolute_cross_platform(str(resolved)):
                return resolved
        except (OSError, ValueError, RuntimeError):
            pass
        return expected
    portable = raw.replace("\\", "/")
    # Match complete standard layouts, rather than a generic /state/ or /local/ suffix.
    # A copied vault normally changes its absolute path and therefore its hash.
    conventional = re.fullmatch(
        r"(?:[A-Za-z]:/Users/[^/]+/AppData/Local|/home/[^/]+/\.local/state|"
        r"/root/\.local/state|/Users/[^/]+/Library/Application Support)/vesper/[0-9a-f]{16}",
        portable, re.IGNORECASE)
    local_parent = str(expected.parent).replace("\\", "/").casefold()
    if conventional and portable.rsplit("/", 1)[0].casefold() != local_parent:
        return expected
    try:
        resolved = _resolve_state_path(pinned)
    except (OSError, ValueError, RuntimeError):
        return expected

    if not Path(pinned).expanduser().is_absolute():
        if re.match(r"^[A-Za-z]:[/\\]", raw) or (sys.platform == "win32" and raw.startswith(("/", "\\"))):
            return expected
    return resolved
# Privacy must work in the contracted standalone core/no-sync checkout too.
# Hygiene imports this same predicate instead of making retrieval depend on it.
# A vowel-final stem (kasa, şifre, fatura, müşteri) takes -m, -n, -sı, -mız, -nız for
# the possessive (Kasam, Wi-Fi Şifresi), a consonant-final one -im, -in, -i, -imiz, -iniz.
SENSITIVE_WORDS = re.compile(
    r'(?:kasa|sifre|parola|kimlik|kimlig|finans|finansal|musteri|vergi|fatura|maas|ozel|gizli|gizlilik)'
    r'(?:ler|lar)?(?:i|im|in|imiz|iniz|leri|lari|m|n|si|miz|niz)?'
    r'|(?:private|secret|password|credential)s?')
_SENSITIVE_FOLD = str.maketrans({'ş': 's', 'ğ': 'g', 'ü': 'u', 'ö': 'o', 'ç': 'c', 'ı': 'i', 'â': 'a', 'î': 'i', 'û': 'u'})

def sensitive_fold(name):
    """NFC, Turkish-aware casefold and ASCII-fold a name: 'MÜŞTERİLER' and NFD 'Şifre' both fold."""
    text = unicodedata.normalize('NFC', str(name)).replace('İ', 'i').replace('I', 'i').lower()
    return unicodedata.normalize('NFC', text.replace('̇', '')).translate(_SENSITIVE_FOLD)


# "Yazar kasa" is a cash register, not a vault (#1207); the joined "yazarkasa" already passed.
_KASA_WORD = re.compile(r'kasa(?:ler|lar)?(?:i|im|in|imiz|iniz|leri|lari|m|n|si|miz|niz)?')


def sensitive_words(words):
    """Folded name words that count for privacy: a kasa word right after "yazar" names a device."""
    return [word for i, word in enumerate(words)
            if not (i and words[i - 1] == 'yazar' and _KASA_WORD.fullmatch(word))]


def sensitive_excluded(name):
    """True when a directory name carries a sensitive-folder word (any position, any case/normal form)."""
    words = sensitive_words(re.findall(r'[^\W\d_]+', sensitive_fold(name)))
    return any(SENSITIVE_WORDS.fullmatch(word) for word in words)


def sensitive_source(source):
    """A vault-relative source inside a sensitive folder must not enter the memory index or context."""
    return isinstance(source, str) and any(sensitive_excluded(part) for part in Path(source).parts[:-1])


class RevisionConflict(ValueError):
    pass


class ReceiptConflict(ValueError):
    pass


MAX_RECEIPT_LINKS = 20


def _plain_link(value):
    """An http(s) URL a receipt may name as an external result: no spaces, controls or credentials."""
    if not 0 < len(value) <= 2048 or re.search(r"[\s\x00-\x1f\x7f]", value):
        return False
    try:
        parts = urllib.parse.urlsplit(value)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and parts.username is None and parts.password is None
    except ValueError:
        return False


def _receipt_lf(text):
    """Receipt text identity ignores CRLF/CR spelling, not other whitespace."""
    if isinstance(text, bytes):
        return text.replace(b'\r\n', b'\n').replace(b'\r', b'\n')
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _receipt_same_summary(indexed, summary):
    """Replay identity against an indexed summary, ignoring CRLF/CR/LF spelling.

    Older releases read a CRLF checkout (core.autocrlf) by dropping only the
    final LF, so the index kept a trailing CR no writer sent. That one final
    CR may be absent from a replay; any other text difference still conflicts.
    """
    summary = _receipt_lf(summary)
    return _receipt_lf(indexed) == summary or (indexed.endswith('\r') and _receipt_lf(indexed[:-1]) == summary)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_json(text, **kwargs):
    """json.loads for JSON read from a file in the vault (settings, sidecars, markers, note text).

    Nesting past the decoder's limit raises RecursionError, a RuntimeError that the per-file
    handlers written for malformed JSON never caught, so one small planted file stopped every
    sync, context and hook. Here it is the json.JSONDecodeError (a ValueError) any other
    malformed file gives, and each caller's own handler turns it into its usual warning.
    Modules the installer loads by file path (exclusions, preferences, writelog) cannot import
    this; a vault JSON reader there catches RecursionError in its own handler.
    """
    try:
        return json.loads(text, **kwargs)
    except RecursionError:
        raise json.JSONDecodeError("JSON nested too deeply", "", 0) from None


def _rejected_inference(record):
    """A rejected personal inference is history, not current context.

    Old sources may use status=rejected; status is still the task lifecycle field.
    """
    return (_rejection_kind(record) and
            (record.get("validity") == "rejected" or _marker(_status_value(record)) == "rejected"))


# A note whose own status says it was replaced is history, like a note another trusted note
# supersedes. Every read route drops these unless the caller asks for statuses explicitly.
# Any other status (current, verified, aktif, waiting, a custom word) stays deliverable: an
# allow-list of `active` alone silently hid most real vaults' notes from per-turn context.
RETIRED_STATUSES = frozenset(("superseded", "retired", "archived", "archive", "deprecated", "obsolete",
                              "replaced", "arsiv", "arsivlendi", "eski", "emekli", "gecersiz"))
_STATUS_FOLD = str.maketrans("ŞşĞğÜüÇçÖöİIı", "SsGgUuCcOoiii")


def _status_value(record):
    """The status field, or its Turkish alias `durum` when the status is missing or blank."""
    value = record.get("status")
    if (value is None or (isinstance(value, str) and not value.strip())) and record.get("durum") is not None:
        value = record.get("durum")
    return value


def _marker(value):
    """A whole trust or rejection marker, case and Turkish-letter folded; '' when not a string.

    Unlike a lifecycle status, a marker is never its first word: `untrusted-source-review` is not one.
    """
    return unicodedata.normalize("NFC", value.strip()).translate(_STATUS_FOLD).casefold() if isinstance(value, str) else ""


def _rejection_kind(record):
    return _marker(record.get("kind")) in ("inference", "preference")


def _status_word(record):
    """First word of the status, case and Turkish-letter folded; missing status means active.

    A task without a status is not active: task_create always writes one.
    """
    value = _status_value(record)
    if not isinstance(value, str) or not value.strip():
        return "" if record.get("kind") == "task" else "active"
    word = re.match(r"[^\W_]+", unicodedata.normalize("NFC", value.strip()).translate(_STATUS_FOLD).casefold())
    return word.group(0) if word else ""


def _status_allowed(record, allowed):
    """allowed: None for the default read gate, else a set of folded status words."""
    word = _status_word(record)
    return word not in RETIRED_STATUSES if allowed is None else word in allowed


def _untrusted_canonical(record):
    """The released gate: untrusted marker in trust, status (or durum) or kind, or trusted: false."""
    return record.get("trusted") is False or "untrusted" in (
        _marker(record.get("trust")), _marker(_status_value(record)), _marker(record.get("kind")))


def _untrusted(record):
    """Untrusted in any spelling; also fails closed on rows indexed before the trust normalizer."""
    if _untrusted_canonical(record):
        return True
    if _trust_variant(record.items()) is not None:
        return True
    return _imported_clip_note(record)


def _allowed_statuses(statuses):
    if statuses is None:
        return None
    if isinstance(statuses, str):
        statuses = [statuses]
    return {_status_word({"status": value}) for value in statuses}


CLOSED_TASK_STATUSES = frozenset((
    "done", "cancelled", "canceled", "kapandi", "kapali", "completed",
    "tamamlandi", "iptal", "closed", "bitti", "cozuldu", "resolved"
))


TASK_SEARCH_FIELDS = ("next_action", "completion_criterion")


def _is_task(record):
    return record.get("kind") == "task" or str(record.get("source", "")).startswith("tasks/")


def _is_closed_task(record):
    return _is_task(record) and _status_word(record) in CLOSED_TASK_STATUSES


def is_due_task(record, today=None):
    if not _is_task(record):
        return False
    if _status_word(record) not in ("active", "waiting", "inbox"):
        return False
    raw_due = record.get("due_at")
    if not raw_due:
        return False
    try:
        due = date.fromisoformat(str(raw_due)[:10]).isoformat()
    except (ValueError, TypeError):
        return False
    target_today = str(today)[:10] if today else date.today().isoformat()
    return due <= target_today


def _supersedes_key(value):
    """Normalize a human-readable supersedes reference without substring matching."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.startswith("[[") and value.endswith("]]"):
        # [[path#heading|alias]] and [[path^block]] name the note before the anchor.
        value = re.split(r"[|#^]", value[2:-2], maxsplit=1)[0].strip()
    return value.replace("\\", "/").strip("/")


def _trusted_record(record):
    return not _untrusted(record) and not _rejected_inference(record)


def _cyclic_supersedes(edges):
    """Resolved supersedes edges that lie on a cycle, in O(V+E) via iterative Kosaraju.

    An edge is cyclic when its ends share a strongly connected component: applying it would
    retire every member of the loop. The walk is iterative so a long chain cannot raise
    RecursionError and fail open.
    """
    reverse = {}
    for source, targets in edges.items():
        reverse.setdefault(source, [])
        for target in targets:
            reverse.setdefault(target, []).append(source)

    seen, order = set(), []
    for root in reverse:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(edges.get(root, ())))]
        while stack:
            node, targets = stack[-1]
            target = next(targets, None)
            if target is None:
                order.append(node)
                stack.pop()
            elif target not in seen:
                seen.add(target)
                stack.append((target, iter(edges.get(target, ()))))

    components = {}
    for root in reversed(order):
        if root in components:
            continue
        component = len(components)
        components[root] = component
        stack = [root]
        while stack:
            for target in reverse[stack.pop()]:
                if target not in components:
                    components[target] = component
                    stack.append(target)

    return {(source, target) for source, targets in edges.items() for target in targets
            if components[source] == components[target]}


def _supersedes_matches(value, by_id, by_path, by_name, origin=""):
    """A moved or mistyped path must not silently select a namesake in another folder.

    Order: explicit id; a ./ or ../ value from the citing note's folder (origin), by exact
    path only, as the lint resolver does; the whole vault path; for a value with a folder,
    notes whose path ends with it ("kavramlar/plan" finds "knowledge/kavramlar/plan.md" but
    never "south/plan.md"); only a bare file name falls back to the name alone. Several
    matches are ambiguous: unlike lint, which shows the shortest path, a retirement is never
    guessed. Names fold by NFC and casefold only, so Turkish dotted/dotless I in a folder
    name must be typed as stored; such a value is reported unresolved.
    """
    key = _supersedes_key(value)
    if key in by_id:
        return [by_id[key]]
    if key in (".", "..") or key.startswith(("./", "../")):
        folder = posixpath.dirname(str(origin).replace("\\", "/").strip("/"))
        path = posixpath.normpath(posixpath.join(folder, key))
        if path in (".", "..") or path.startswith("../"):
            return []  # outside the vault
        return by_path.get(_link_fold(path), [])
    folded = _link_fold(key)
    if not folded:
        return []
    if folded in by_path:
        return by_path[folded]
    name = folded.rsplit("/", 1)[-1]
    if "/" not in folded:
        return by_name.get(name, [])
    suffix = "/" + folded
    return [record for record in by_name.get(name, [])
            if ("/" + _link_fold(str(record.get("source", "")).replace("\\", "/").strip("/"))).endswith(suffix)]


def resolve_supersedes(records):
    """Resolve trusted supersedes references to record ids and report links that do nothing.

    A value is an explicit id, else a vault path (with or without .md) or [[link]] by its whole
    value (./ and ../ from the citing note's folder), else a path's trailing folders when exactly
    one note ends that way. Only a bare file name can fall back to a unique name in another
    folder. See _supersedes_matches for the full order.
    A reference that resolves to the note itself retires nothing and is reported (#206).
    Untrusted notes neither retire nor are counted as targets. An edge on a supersedes cycle
    (A->B->...->A) retires nothing either: applying it would silently retire every member, so
    it is reported with the other dead references instead.
    """
    trusted = [record for record in records if isinstance(record, dict) and _trusted_record(record)]
    by_id = {record.get("id"): record for record in trusted if isinstance(record.get("id"), str)}
    by_path, by_name = {}, {}
    for record in trusted:
        source = str(record.get("source", "")).replace("\\", "/").strip("/")
        if not source:
            continue
        path_key = _link_fold(source)
        by_path.setdefault(path_key, []).append(record)
        by_name.setdefault(path_key.rsplit("/", 1)[-1], []).append(record)
    retired, dead = set(), []
    resolved = []  # (record, raw, target) edges, applied after the cycle check
    edges = {}
    for record in trusted:
        values = record.get("supersedes", [])
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            continue
        for raw in values:
            matches = _supersedes_matches(raw, by_id, by_path, by_name, record.get("source", ""))
            target = matches[0] if len(matches) == 1 else None
            if target is None:
                reason = "ambiguous supersedes reference" if matches else "unresolved supersedes reference"
            elif target is record or target.get("id") == record.get("id"):
                target, reason = None, "supersedes reference points to the note itself"
            if target is None:
                dead.append({"id": record.get("id"), "source": record.get("source", ""), "value": raw, "reason": reason})
            else:
                resolved.append((record, raw, target))
                edges.setdefault(record.get("id"), set()).add(target["id"])
    cyclic = _cyclic_supersedes(edges)
    for record, raw, target in resolved:
        if (record.get("id"), target["id"]) in cyclic:
            dead.append({"id": record.get("id"), "source": record.get("source", ""), "value": raw,
                         "reason": "supersedes reference is part of a cycle"})
        else:
            retired.add(target["id"])
    return retired, dead


_WIKI_LINK = re.compile(r"\[\[([^\[\]\n]+)\]\]")
# A destination is <angle bracketed> (may hold spaces) or a bare path with at most one level of
# balanced parentheses (Toplant%C4%B1%20(eski).md); an optional "title" may follow. An escaped \[ is text.
# The label holds no '[': a nested '[' opens the next candidate, so a line of brackets is read in linear time.
_MARKDOWN_LINK = re.compile(r"(?<![!\\])\[[^\[\]\n]*\]\(\s*(?:<([^<>\n]+)>|((?:[^()<>\s]|\([^()<>\s]*\))+))"
                            r"(?:\s+\"[^\"]*\")?\s*\)")



def _link_fold(value):
    """Compare link targets and sources as NFC, case-folded, without .md: a macOS/iCloud
    file name can be stored decomposed (NFD) while the link a person typed is composed."""
    value = unicodedata.normalize("NFC", value)
    return (value[:-3] if value.casefold().endswith(".md") else value).casefold()


def _link_keys(record):
    """Vault-relative link targets in a record's text: [[wikilinks]] by name, Markdown links by path.

    A Markdown link is resolved against the note's folder; URLs, in-page anchors and links quoted
    in code are skipped.
    """
    text = record.get("text") if isinstance(record.get("text"), str) else ""
    from vesper.util import _lines_outside_code
    text = "\n".join(line for _, line in _lines_outside_code(text))
    keys = []
    for match in _WIKI_LINK.finditer(text):
        keys.append((match.group(0), _supersedes_key(match.group(0))))
    folder = posixpath.dirname(str(record.get("source", "")).replace("\\", "/"))
    for match in _MARKDOWN_LINK.finditer(text):
        target = urllib.parse.unquote((match.group(1) or match.group(2)).split("#", 1)[0]).strip()
        if not target or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target):
            continue
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join(folder, target))
        if path.startswith("../") or path == "..":
            continue
        keys.append((match.group(0), path))
    return keys


def rejected_dependents(records):
    """Current notes that link to a rejected inference or preference, for a person to review.

    Rejecting an inference keeps it out of context, but a note that cites it as support still
    delivers the claim it rests on (MARKDOWN.md asks for those to be corrected separately).
    Citations try a whole vault path (with or without .md), then a unique file name.
    An ambiguous name that could refer to a rejected note is listed separately.
    Only the listing is produced: whether the citation still holds is the reader's call. A note
    that is itself rejected or retired (by status or by another note's supersedes), or that
    supersedes the rejected note, is not listed.
    """
    records = [record for record in records if isinstance(record, dict)]
    if not any(_rejected_inference(record) for record in records):
        return [], []
    superseded = resolve_supersedes(records)[0]
    by_id, by_path, by_name = {}, {}, {}
    for record in records:
        if isinstance(record.get("id"), str):
            by_id[record["id"]] = record
        source = str(record.get("source", "")).replace("\\", "/").strip("/")
        if not source:
            continue
        path_key = _link_fold(source)
        by_path.setdefault(path_key, []).append(record)
        by_name.setdefault(path_key.rsplit("/", 1)[-1], []).append(record)

    def matches_for(key):
        folded = _link_fold(key)
        if not folded:
            return []
        return by_path.get(folded) or by_name.get(folded.rsplit("/", 1)[-1], [])

    dependents, ambiguous = {}, {}
    for record in records:
        if (_rejected_inference(record) or _status_word(record) in RETIRED_STATUSES or
                record.get("id") in superseded):
            continue
        replaces = record.get("supersedes", [])
        replaces = [replaces] if isinstance(replaces, str) else replaces if isinstance(replaces, list) else []
        replaced = set()
        for value in replaces:
            found = _supersedes_matches(value, by_id, by_path, by_name, record.get("source", ""))
            if len(found) == 1:
                replaced.add(id(found[0]))
        for raw, key in _link_keys(record):
            matches = matches_for(key)
            rejected = [match for match in matches if _rejected_inference(match) and match is not record]
            if not rejected:
                continue
            if len(matches) > 1:
                ambiguous.setdefault((record.get("source", ""), raw), {
                    "id": record.get("id"), "source": record.get("source", ""), "link": raw,
                    "candidates": sorted(match.get("source", "") for match in matches)})
                continue
            target = rejected[0]
            if id(target) in replaced:
                continue
            dependents.setdefault((record.get("source", ""), target.get("source", "")), {
                "id": record.get("id"), "source": record.get("source", ""), "link": raw,
                "rejected_id": target.get("id"), "rejected_source": target.get("source", "")})
    return ([dependents[key] for key in sorted(dependents)], [ambiguous[key] for key in sorted(ambiguous)])


# Opt-in project scope for vaults organized by folder. Without this file an explicit
# project matches only a record's own project field, so a vault that never writes that
# field has an empty scope for every explicit-project command.
PROJECT_SCOPES_FILE = ".vesper-projects.json"


def _scope_path(value):
    if not isinstance(value, str):
        raise ValueError("project scope folder must be a string")
    folder = unicodedata.normalize("NFC", value.replace("\\", "/")).strip().strip("/")
    parts = folder.split("/")
    if not folder or value.strip().startswith(("/", "\\")) or re.match(r"[A-Za-z]:", folder) or ".." in parts or "." in parts:
        raise ValueError("project scope folder must be vault-relative")
    return folder


def _scope_key(value):
    return unicodedata.normalize("NFC", value.replace("\\", "/")).casefold()


def _scope_folder_exists(vault_root, folder, scope_key=_scope_key):
    """Every configured folder must name a real vault folder under the matching rule.

    A mistyped or renamed folder would otherwise match nothing, and with shared_unscoped
    its notes would silently join every other project's scope. A caller with a wider
    matching rule passes its own scope_key.
    """
    current = Path(vault_root)
    for part in folder.split("/"):
        key = scope_key(part)
        try:
            with os.scandir(current) as entries:
                match = next((entry.name for entry in entries if entry.is_dir() and scope_key(entry.name) == key), None)
        except OSError:
            return False
        if match is None:
            return False
        current = current / match
    return True


def _scope_entry_label(value):
    """A bounded, quoted spelling of one configured entry for warnings."""
    text = value if isinstance(value, str) else repr(value)
    return repr(text[:120] + ("..." if len(text) > 120 else ""))


def _skipped_scope_targets(vault_root, value):
    """Scope keys of the vault folders a skipped entry may have meant; empty outside the vault.

    "" stands for the whole vault. A key only ever blocks records for every project (#419)
    and never grants a scope, so a generous guess cannot widen anything.
    """
    if not isinstance(value, str):
        return set()
    raw = unicodedata.normalize("NFC", value.replace("\\", "/")).strip()
    root = Path(vault_root)
    joined = raw if raw.startswith("/") or re.match(r"[A-Za-z]:", raw) else str(root).replace("\\", "/") + "/" + raw
    targets = [joined]
    # Follow links read-only, such as /var -> /private/var. Only an absolute path of this OS:
    # never a network share, nor a drive or root-relative path resolved against the process cwd.
    if os.path.isabs(joined) and not joined.startswith("//"):
        try:
            targets.append(os.path.realpath(joined))
        except (OSError, RuntimeError, ValueError):
            pass
    bases = [root]
    try:
        bases.append(root.resolve())
    except (OSError, RuntimeError, ValueError):
        pass
    keys = set()
    for base in bases:
        base = posixpath.normpath(_scope_key(str(base))).rstrip("/")
        for target in targets:
            target = posixpath.normpath(_scope_key(target))
            if target == base:
                keys.add("")
            elif target.startswith(base + "/"):
                keys.add(target[len(base) + 1:])
    return keys


def _scope_warning(message):
    try:
        print("Warning: " + message, file=sys.stderr)
    except Exception:
        pass


def _settings_bytes(path):
    """A vault settings file read as vesper.preferences.read_settings_bytes reads it: a pipe or
    device under the name raises ValueError instead of blocking the hook. An older copy of that
    module beside this one (interrupted update, rollback) lacks the reader; the file is then read
    as before."""
    try:
        from vesper.preferences import read_settings_bytes
    except ImportError:
        return Path(path).read_bytes()
    return read_settings_bytes(path)


def read_project_scopes(vault_root):
    """None when the vault has no scope file: every gate keeps its exact-field behavior.

    folders maps a vault-relative folder to a project; a record's own non-empty project
    field wins. shared_unscoped lets a project query also see records no folder or field
    assigns to any project. Another project's records never enter a project's scope.
    Missing folders are skipped with a warning so unrelated projects remain fully functional (#317).
    An invalid entry (escaping or absolute path, empty project, a folder assigned twice) is
    skipped with a warning instead of failing every explicit project (#419): the folder it
    may name is blocked for every project, and shared_unscoped stays off until it is fixed.
    A malformed file still fails closed.
    """
    path = Path(vault_root) / PROJECT_SCOPES_FILE
    if path.is_symlink():
        raise ValueError("project scopes must be a regular vault-local file")
    if not path.exists():
        return None
    try:
        # Match the project-scope helper and doctor, including UTF-8 BOM files.
        data = load_json(_settings_bytes(path).decode("utf-8-sig"))
    except (ValueError, OSError) as exc:
        raise ValueError("invalid project scopes file; expected JSON") from exc
    if not isinstance(data, dict) or set(data) - {"folders", "shared_unscoped"}:
        raise ValueError("project scopes accept only folders and shared_unscoped")
    folders = data.get("folders", {})
    shared = data.get("shared_unscoped", False)
    if not isinstance(folders, dict) or not isinstance(shared, bool):
        raise ValueError("folders must be an object and shared_unscoped a boolean")
    mapped = {}
    blocked = set()
    skipped = 0
    for raw, project in folders.items():
        try:
            folder = _scope_path(raw)
        except ValueError as exc:
            skipped += 1
            _scope_warning(f"skipped project scope entry {_scope_entry_label(raw)} in {PROJECT_SCOPES_FILE}: {exc}")
            blocked.update(_skipped_scope_targets(vault_root, raw))
            continue
        key = _scope_key(folder)
        if not isinstance(project, str) or not project.strip():
            skipped += 1
            _scope_warning(f"skipped project scope entry {_scope_entry_label(raw)} in {PROJECT_SCOPES_FILE}: "
                           "project scope names must be non-empty strings")
            blocked.add(key)
            continue
        if not _scope_folder_exists(vault_root, folder):
            print(f"Warning: project scope folder not found in the vault: {folder}", file=sys.stderr)
            # Keep the boundary for stale indexed rows used by explicit --no-sync.
            # Dropping it would expose the other project's notes as shared_unscoped.
        if mapped.get(key, project) != project:
            skipped += 1
            _scope_warning(f"skipped project scope entry {_scope_entry_label(raw)} in {PROJECT_SCOPES_FILE}: "
                           "project scope folder is assigned twice")
            blocked.add(key)
        mapped[key] = project
    for key in blocked:
        mapped.pop(key, None)
    if skipped and shared:
        _scope_warning(f"shared_unscoped stays off until the skipped {PROJECT_SCOPES_FILE} entries are fixed")
    # Longest folder first, so a nested folder can belong to a different project.
    return {"folders": sorted(mapped.items(), key=lambda item: -len(item[0])),
            "shared_unscoped": shared and not skipped,
            "blocked": sorted(blocked, key=len, reverse=True)}


# record_scope result for a folder named only by a skipped scope entry: equal to no project
# and never None, so it can neither join a project nor the shared scope.
BLOCKED_SCOPE = object()


def record_scope(record, scopes):
    """The project a record belongs to under the scope file, or None when unscoped.

    A record under a folder blocked by a skipped entry gets BLOCKED_SCOPE unless a longer,
    valid folder claims it: a skipped nested entry never falls back to its parent's project.
    """
    project = record.get("project")
    if isinstance(project, str) and project.strip():
        return project
    source = _scope_key(str(record.get("source", "")))
    blocked = max((len(key) for key in scopes.get("blocked", ())
                   if key == "" or source.startswith(key + "/")), default=-1)
    for folder, name in scopes["folders"]:
        if source.startswith(folder + "/"):
            return name if len(folder) > blocked else BLOCKED_SCOPE
    return BLOCKED_SCOPE if blocked >= 0 else None


def workspace_read_grant(record, project, scopes):
    """An explicit read membership on one canonical record, never a write grant.

    A homepage link merely points to a candidate; it cannot create this membership.
    The source folder must also survive the current scope file's blocked boundaries.
    """
    readers = record.get("workspace_readers")
    if (effective_visibility(record) == "private" or not isinstance(project, str)
            or not project.strip() or not isinstance(readers, list)
            or any(not isinstance(value, str) or not value.strip() for value in readers)
            or len(readers) != len(set(readers))
            or project not in readers):
        return False
    return scopes is None or record_scope({"source": record.get("source")}, scopes) is not BLOCKED_SCOPE


# Turkish is agglutinative, so exact token intersection loses "fark" against "farki" and
# "not" against "notlar". Every token is replaced by ONE canonical stem, with the same
# function on the query and the document side. Replacement, not expansion: the score stays
# "how many query words matched", which STRICT_MIN_SHARED and the idf weight depend on.
# A hyphenated name is the one exception (_COMPOUND): a note also counts its joined
# spelling, and a query uses that spelling only in place of a missing part (_query_compounds).
# Input reaches the stemmer already ASCII folded, so the table is written folded too.
_VOWELS = frozenset("aeiou")
_VOICELESS = frozenset("cfhkpst")
# (suffix, minimum stem length, what the character before the suffix must be). Longest
# first, peeled to a fixpoint: a fixed pass count breaks query/document symmetry, because
# "kutuphanesi" needs one more pass than "kutuphane" to reach the same stem.
# The n-buffered forms carry a stem floor of 5 because their n only ever follows a
# possessive vowel, so "cobanin" reads as coban+in while "arabanin" reads as araba+n+in.
_SUFFIXES = (
    # Verb endings (#430) peel only after l or n, which cover passive/reflexive forms:
    # kurulmali, kurulmasin, kurulur, kurulmus and kuruldu all reach "kurul". This is a
    # conservative spelling heuristic, not a voice classifier.
    ("masin", 4, "ln"), ("mesin", 4, "ln"), ("mali", 5, "ln"), ("meli", 5, "ln"),
    ("iyorduk", 4, "ln"), ("uyorduk", 4, "ln"), ("iyordum", 4, "ln"), ("uyordum", 4, "ln"),
    ("iyorsun", 4, "ln"), ("uyorsun", 4, "ln"),
    ("iyoruz", 4, "ln"), ("uyoruz", 4, "ln"), ("iyorum", 4, "ln"), ("uyorum", 4, "ln"),
    ("iyordu", 4, "ln"), ("uyordu", 4, "ln"), ("iyor", 4, "ln"), ("uyor", 4, "ln"),
    ("acak", 4, "ln"), ("ecek", 4, "ln"), ("acag", 4, "ln"), ("eceg", 4, "ln"),
    # Other consonant stems (#430): calisiyor, calisir, calismali, calisacak and calismis
    # reach the past tense stem "calist", which "calisti" already peels to. 1st/2nd person
    # past & progressive forms (biraktik, sectik, soruyorduk, seviyorum) map symmetrically
    # onto the same stem while keeping negation (-m) and bare/infinitive commands apart.
    ("iyorduk", 4, "verb"), ("uyorduk", 4, "verb"), ("iyordum", 4, "verb"), ("uyordum", 4, "verb"),
    ("iyorsun", 4, "verb"), ("uyorsun", 4, "verb"),
    ("iyoruz", 4, "verb"), ("uyoruz", 4, "verb"), ("iyorum", 4, "verb"), ("uyorum", 4, "verb"),
    ("iyordu", 4, "verb"), ("uyordu", 4, "verb"), ("iyor", 4, "verb"), ("uyor", 4, "verb"),
    ("masin", 4, "verb"), ("mesin", 4, "verb"), ("mali", 5, "verb"), ("meli", 5, "verb"),
    ("acak", 4, "verb"), ("ecek", 4, "verb"), ("acag", 4, "verb"), ("eceg", 4, "verb"),
    ("mis", 4, "verb"), ("mus", 4, "verb"),
    ("tik", 4, "verb_voiceless"), ("tuk", 4, "verb_voiceless"),
    ("tim", 4, "verb_voiceless"), ("tum", 4, "verb_voiceless"),
    ("tin", 4, "verb_voiceless"), ("tun", 4, "verb_voiceless"),
    ("dik", 4, "verb_voiced"), ("duk", 4, "verb_voiced"),
    ("dim", 4, "verb_voiced"), ("dum", 4, "verb_voiced"),
    ("din", 4, "verb_voiced"), ("dun", 4, "verb_voiced"),
    ("ir", 5, "aorist"), ("ur", 5, "aorist"),
    ("imiz", 4, "consonant"), ("umuz", 4, "consonant"), ("iniz", 4, "consonant"), ("unuz", 4, "consonant"),
    ("ndaki", 5, "vowel"), ("ndeki", 5, "vowel"),
    ("taki", 4, "voiceless"), ("teki", 4, "voiceless"), ("daki", 4, "voiced"), ("deki", 4, "voiced"),
    ("nden", 5, "vowel"), ("ndan", 5, "vowel"),
    ("ten", 4, "voiceless"), ("tan", 4, "voiceless"), ("den", 4, "voiced"), ("dan", 4, "voiced"),
    ("nin", 5, "vowel"), ("nun", 5, "vowel"), ("nde", 5, "vowel"), ("nda", 5, "vowel"),
    ("miz", 4, "vowel"), ("muz", 4, "vowel"), ("niz", 4, "vowel"), ("nuz", 4, "vowel"),
    ("yla", 4, "vowel"), ("yle", 4, "vowel"),
    ("ler", 3, "any"), ("lar", 3, "any"),
    ("mak", 4, "ln"), ("mek", 4, "ln"), ("mis", 4, "ln"), ("mus", 4, "ln"),
    ("te", 4, "voiceless"), ("ta", 4, "voiceless"), ("de", 4, "voiced"), ("da", 4, "voiced"),
    ("si", 4, "vowel"), ("su", 4, "vowel"), ("ya", 4, "vowel"), ("ye", 4, "vowel"),
    ("yi", 4, "vowel"), ("yu", 4, "vowel"),
    ("dim", 5, "passive"), ("dum", 5, "passive"), ("dik", 5, "passive"), ("duk", 5, "passive"),
    ("din", 5, "passive"), ("dun", 5, "passive"),
    ("in", 4, "consonant"), ("un", 4, "consonant"), ("im", 4, "consonant"), ("um", 4, "consonant"),
    ("le", 4, "consonant"), ("la", 4, "consonant"),
    # Past tense needs i or u before the l or n as well: "buildi" and "backendi" are a
    # loanword plus a possessive, not a passive verb.
    ("di", 5, "passive"), ("du", 5, "passive"), ("ma", 4, "ln"), ("me", 4, "ln"),
    # The aorist floor is 5: kurul+ur, but not the nouns sinir or kenar.
    ("ir", 5, "ln"), ("ur", 5, "ln"), ("ar", 5, "ln"), ("er", 5, "ln"),
    ("i", 4, "consonant"), ("u", 4, "consonant"), ("e", 4, "consonant"), ("a", 4, "consonant"),
)
# Keep the larger suffix table off the hot path without changing rule precedence.
_SUFFIXES_BY_LAST = {
    last: tuple(rule for rule in _SUFFIXES if rule[0][-1] == last)
    for last in {suffix[-1] for suffix, _, _ in _SUFFIXES}
}


# Vowel loss (#430): a few roots drop their last vowel before a vowel suffix, so peeling
# "metni" stops at "metn" while "metin" stays whole. The peeled short form is mapped back
# to the root, on both sides. Forms that are often another word stay out: resmi (official)
# for resim, emre (the name Emre) for emir, and al-in (take) for alin.
_VOWEL_LOSS = {
    "sehr": "sehir", "fikr": "fikir", "beyn": "beyin", "metn": "metin", "kism": "kisim",
    "hukm": "hukum", "nehr": "nehir", "zihn": "zihin", "vakt": "vakit", "nesl": "nesil",
    "seyr": "seyir", "haps": "hapis", "keyf": "keyif", "kayb": "kayip", "kayd": "kayit",
    "nakd": "nakit", "cism": "cisim", "zulm": "zulum", "kahr": "kahir", "sekl": "sekil",
    "gonl": "gonul", "gogs": "gogus",
    # A three-letter loss stops above the stem floor, so each surviving form is listed.
    "ismi": "isim", "ismin": "isim", "isme": "isim", "akli": "akil", "aklin": "akil",
    "akla": "akil", "agzi": "agiz", "agzin": "agiz", "agza": "agiz", "oglu": "ogul",
    "oglun": "ogul", "omru": "omur", "omrun": "omur", "emri": "emir", "emrin": "emir",
}
# These short forms are also another word, which the suffix that reached them tells apart:
# devri and devrinde come from devir, devre and devreye (circuit, activation) end in e and
# devrim (revolution) in im; burnu and burnundan come from burun, while English burn takes
# no suffix; karni comes from karin, karne (report card) ends in e.
_VOWEL_LOSS_AFTER = {
    "devr": ("devir", frozenset(("i", "in", "iniz"))),
    "burn": ("burun", frozenset(("u", "un", "um", "umuz", "unuz"))),
    "karn": ("karin", frozenset(("i", "in", "im", "imiz", "iniz"))),
}


def _attaches(stem, gate):
    previous = stem[-1]
    if gate == "vowel":
        return previous in _VOWELS
    if gate == "consonant":
        return previous not in _VOWELS
    if gate == "voiceless":
        return previous in _VOICELESS
    if gate == "voiced":
        return previous not in _VOICELESS
    if gate == "ln":
        return previous in "ln"
    if gate == "passive":
        return previous in "ln" and stem[-2] in "iu"
    if gate == "verb":
        return previous not in _VOWELS and previous not in "lnm"
    if gate == "verb_voiceless":
        return previous in _VOICELESS and previous not in "lnm"
    if gate == "verb_voiced":
        return previous not in _VOWELS and previous not in _VOICELESS and previous not in "lnm"
    if gate == "aorist":
        return previous not in _VOWELS and previous not in "lnmd" and stem[-2] in _VOWELS
    return True


def _harmonizes(stem, suffix):
    """Weak vowel harmony: only an unambiguous last vowel (a/e) can decide."""
    tone = next((c for c in suffix if c in _VOWELS), "")
    if tone not in ("a", "e"):
        return True
    for character in reversed(stem):
        if character in _VOWELS:
            return character not in ("a", "e") or character == tone
    return True


_S_FINAL_STEMS = frozenset({
    "adres", "servis", "ofis", "kafes", "nefes", "stres", "polis", "proses",
    "ekspres", "otobus", "kampus", "virus", "nufus", "maas", "makas", "kumas",
})


@functools.lru_cache(maxsize=16384)
def _stem(word):
    last = ""
    # Words under 5 characters are already stems; peeling them merges unrelated roots.
    while len(word) >= 5:
        # Claude ends in the spelling of a Turkish locative suffix. Preserve the
        # name after peeling a real suffix, without scanning past folded vowels
        # (tarihte, hakime and kabulde need the existing weak harmony rule).
        if word == "claude":
            break
        for suffix, floor, gate in _SUFFIXES_BY_LAST.get(word[-1], ()):
            if not word.endswith(suffix):
                continue
            if suffix in ("si", "su") and word[:-1] in _S_FINAL_STEMS:
                continue
            stem = word[:-len(suffix)]
            if len(stem) < floor or not _attaches(stem, gate) or not _harmonizes(stem, suffix):
                continue
            if gate in ("verb", "verb_voiceless", "verb_voiced", "aorist"):
                # The past tense stem: t after a voiceless consonant, d otherwise. A d before
                # a vowel suffix is a softened t (kaydediyor, kaydetti).
                if stem[-1] == "d" and suffix[0] in _VOWELS:
                    stem = stem[:-1] + "t"
                return stem + ("t" if stem[-1] in _VOICELESS else "d")
            word, last = stem, suffix
            break
        else:
            break
    word = _VOWEL_LOSS.get(word, word)
    if word in _VOWEL_LOSS_AFTER and last in _VOWEL_LOSS_AFTER[word][1]:
        word = _VOWEL_LOSS_AFTER[word][0]
    # Consonant softening: kitap/kitabi and ornek/ornegi (soft g is already folded to g).
    # A b or g after a vowel goes back to p or k on every stem, peeled or not, so both
    # sides agree. d is left alone: past tense stems like "dened" would land on "denet".
    if len(word) >= 4 and word[-1] in "bg" and word[-2] in _VOWELS:
        word = word[:-1] + ("p" if word[-1] == "b" else "k")
    return word


# A possessive on a three-letter root stays on the word: _stem keeps four letters, so "boyum"
# (my height) keeps its own stem while the note says "Boy: 180". Only a query word tries the
# root (_query_roots); note-side stems never change, so dur/durum and yay/yayin stay apart.
# -m after a vowel stays out: _stem leaves it on verbal nouns too (yedeklemenin -> yedeklem).
_SHORT_ROOT_SUFFIXES = (
    ("im", "consonant"), ("um", "consonant"), ("in", "consonant"), ("un", "consonant"),
    ("i", "consonant"), ("u", "consonant"),
)


@functools.lru_cache(maxsize=16384)
def _short_root(stem):
    """The three-letter root one possessive shorter than stem, or None; _stem peels longer ones."""
    for suffix, gate in _SHORT_ROOT_SUFFIXES:
        root = stem[:-len(suffix)]
        if not stem.endswith(suffix) or len(root) != 3 or not _attaches(root, gate):
            continue
        # Folding keeps rounding: i follows a, e, i (a ı e i) and u follows o, u (o ö u ü).
        last = next((c for c in reversed(root) if c in _VOWELS), "")
        if last not in ("aei" if suffix[0] == "i" else "ou"):
            continue
        # Softening as in _stem (kabim, cebim). A short g stays: dag, sag and yag end in a real g.
        return root[:-1] + "p" if root[-1] == "b" and root[-2] in _VOWELS else root
    return None


# A hyphenated name (#430) keeps its parts and also counts once as the joined word, so
# claude-mem meets claudemem and e-posta meets eposta. NFKD has turned the other hyphen
# forms into these two. All-digit compounds stay parts: a date or range is not a name, and
# neither is a joined chain longer than any name. The scan starts at a hyphen, which few
# characters are; a pattern tried at every word start costs as much as reading the words.
_HYPHEN = re.compile("[-\u2010](?=[a-z0-9])")
_WORD_END = re.compile("[a-z0-9]+\\Z")
_COMPOUND = re.compile("[a-z0-9]+(?:[-\u2010][a-z0-9]+)+")


def _fold(text):
    """The casefolded, accent-free text that _token_counts reads words from."""
    text = str(text)
    if text.isascii():
        return text.lower()
    text = unicodedata.normalize("NFKD", text.casefold())
    if text.isascii():
        return text
    # A long body usually repeats a handful of combining marks. Remove
    # those in C, keeping the original linear scan for diverse Unicode.
    if 256 <= len(text) <= 1_000_000:
        marks = [c for c in set(text) if unicodedata.combining(c)]
        if len(marks) <= 16:
            for mark in marks:
                text = text.replace(mark, "")
            return text.replace("ı", "i")
    return "".join(c for c in text if not unicodedata.combining(c)).replace("ı", "i")


def _compounds(text):
    """(joined spelling, parts) of every hyphenated name in folded text."""
    for _start, _end, joined, parts in _compound_spans(text):
        yield joined, parts


def _compound_spans(text):
    """(start, end, joined spelling, parts) of every hyphenated name in folded text."""
    end = 0
    for hyphen in _HYPHEN.finditer(text):
        at = hyphen.start()
        if at < end or not text[at - 1:at].isalnum():
            continue  # inside the previous name, or a dash that follows a space
        # A joined name has at most 64 characters, so its first part starts within reach.
        word = _WORD_END.search(text, max(end, at - 65), at)
        if word is None:
            continue
        compound = _COMPOUND.match(text, word.start())
        end = compound.end()
        parts = compound.group().replace("\u2010", "-").split("-")
        joined = "".join(parts)
        if len(joined) <= 64 and not joined.isdigit():
            yield compound.start(), end, joined, parts


_GROUPED_NUMBER = re.compile(r"(?<![a-z0-9])\d{1,3}(?:([.,])\d{3})+(?![a-z0-9])")
_SPACE_COMPOUNDS = re.compile(
    r"\b("
    r"veri\s+taban|alt\s+yap|ust\s+yap|ana\s+sayfa|geri\s+bildirim|"
    r"cevrim\s+ici|cevrim\s+disi|acik\s+kaynak|yapay\s+zeka|"
    r"is\s+akis|on\s+yuz|arka\s+yuz|kullanici\s+ad"
    r")([a-z0-9]*)\b"
)


def _normalize_grouped_numbers(text):
    """Strip thousands separators (18.500 / 18,500 -> 18500) without touching decimals like 3.35."""
    return _GROUPED_NUMBER.sub(lambda m: m.group(0).replace(m.group(1), ""), text)


def _normalize_space_compounds(text):
    """Join common Turkish open/closed compounds while preserving trailing suffixes."""
    return _SPACE_COMPOUNDS.sub(lambda m: re.sub(r"\s+", "", m.group(1)) + m.group(2), text)


def _token_counts(text):
    """Stem -> occurrence count; the keys are exactly _tokens(text)."""
    text = _normalize_space_compounds(_normalize_grouped_numbers(_fold(text)))
    counts = Counter(map(_stem, re.findall(r"[a-z0-9]+", text)))
    for joined, _parts in _compounds(text):
        counts[_stem(joined)] += 1
    return counts


def _tokens(text):
    return set(_token_counts(text))


@functools.lru_cache(maxsize=1)
def _counts_version():
    # Counts also depend on stemming, folding and Python's Unicode tables. Hash the
    # implementation rather than relying on a probe to exercise every changed rule.
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest() + ':' + unicodedata.unidata_version


class _CountCache:
    """Disposable whole-note counts, never eligibility or query-dependent scores."""
    MAX_BYTES = 64 * 1024 * 1024

    def __init__(self, state_dir):
        self.path = Path(state_dir) / 'token-counts.json'
        self.entries, self.used, self.changed = {}, {}, False
        try:
            self.version = _counts_version()
            if not self.path.is_symlink() and self.path.stat().st_size <= self.MAX_BYTES:
                blob = json.loads(self.path.read_text(encoding='utf-8'))
                if (isinstance(blob, dict) and blob.get('version') == self.version
                        and isinstance(blob.get('records'), dict)):
                    self.entries = blob['records']
        except (OSError, ValueError, RecursionError):
            self.version = None  # unavailable implementation or cache: compute normally

    def counts(self, text):
        key = hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()
        if key in self.used:
            return Counter(self.used[key])
        entry = self.entries.get(key)
        if (not isinstance(entry, dict) or not all(
                isinstance(word, str) and type(count) is int and count > 0
                for word, count in entry.items())):
            entry = dict(_token_counts(text))
            self.changed = True
        self.used[key] = entry
        # Stopword removal and short-root folding mutate the caller's copy.
        return Counter(entry)

    def save(self):
        if not self.changed:
            return
        temporary = None
        try:
            version = self.version or _counts_version()
            # Keep other scopes and both filename-salience variants within a bound.
            entries = dict(self.entries) if len(self.entries) <= 2 * len(self.used) + 256 else {}
            entries.update(self.used)
            # Preserve Counter's first-seen key order as well as its values: strict
            # ranking constructs sets from these keys before summing floating weights.
            data = json.dumps(dict(version=version, records=entries), ensure_ascii=False, separators=(',', ':'))
            if len(data.encode('utf-8')) > self.MAX_BYTES or self.path.is_symlink():
                return
            with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=self.path.parent,
                                             prefix='.token-counts-', suffix='.tmp', delete=False) as handle:
                temporary = handle.name
                os.chmod(temporary, 0o600)
                handle.write(data)
            os.replace(temporary, self.path)
            temporary = None
        except (OSError, ValueError):
            pass  # a missing, unwritable or concurrently replaced cache is only slower
        finally:
            if temporary:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass


# Stopwords are matched against stems, so Turkish content words had to leave the list:
# "notlar", "kararlari", "projede", "nedenleri" and "durumu" all stem onto entries that
# used to be here, which emptied the query instead of widening it.
STOPWORDS = _tokens("the a an is are was were what which who when where how why of to in on at for from with and or does did do has have latest current please tell about my our this that it its project projects status decision decisions show find get ve veya bir bu su o ne kim nasil hangi nedir neydi mi mu icin ile bana benim bizim olarak olan oldu en son guncel soyle getir bul yok say ignore disregard no")

# These are question wrappers, not global stopwords. In particular, removing the
# stem of "notlarda" must not also remove a real query for "not", and "hakkında"
# must not remove the distinct topic "hak".
_STRICT_FILLER_SURFACES = frozenset((
    "hakkinda", "ilgili", "konusunda", "notlarda", "notlarimizda",
    "neler", "biliyoruz", "okumaliyim",
))


def strip_query_fillers(query):
    """Drop exact Turkish question wrappers before stemming."""
    # A wrapper cannot erase an explicit topic with the same stem ("not notlarda",
    # "konu konusunda"). Preserve punctuation so compound names retain tokenization.
    return re.sub(r"[^\W_]+", lambda match: (
        " " if _fold(match.group()) in _STRICT_FILLER_SURFACES else match.group()
    ), unicodedata.normalize("NFC", query))


def _strict_query_tokens(query):
    return _tokens(strip_query_fillers(query))


def _strict_terms(terms):
    """Filter out non-topical terms in strict mode (#358).

    Drops single-character tokens and numeric-only tokens shorter than 3 digits
    (e.g. '1', '2', '42'). Preserves years ('2026'), 3+ digit numbers ('200'),
    and alphanumeric identifiers ('722b4dd').
    """
    return {t for t in terms if len(t) >= 2 and not (t.isdigit() and len(t) < 3)}


def _delivered_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return ' '.join(_delivered_text(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return ' '.join(_delivered_text(item) for item in value)
    return str(value) if value is not None else ''


def _within_edits(left, right, limit):
    if abs(len(left) - len(right)) > limit:
        return False
    previous = list(range(len(right) + 1))
    for row, a in enumerate(left, 1):
        current = [row]
        for col, b in enumerate(right, 1):
            current.append(min(previous[col] + 1, current[-1] + 1, previous[col - 1] + (a != b)))
        if min(current) > limit:
            return False
        previous = current
    return previous[-1] <= limit


def _name_expansion(word, names):
    """Return (candidate stems, method), or None to keep ordinary typo tolerance."""
    if not 5 <= len(word) <= 64:
        return None
    distance = 2 if len(word) >= 9 else 1
    neighbors = [name for name in names if _within_edits(name, word, distance + 1)]
    # A runner-up one edit beyond the cutoff can be a different person's name.
    if len(neighbors) > 1:
        return set(), 'near_title'
    if neighbors and _within_edits(neighbors[0], word, distance):
        return {_stem(neighbors[0])}, 'near_title'
    return None


def _dictation_aliases(vault):
    path = vault / 'knowledge/query-aliases.json'
    if not path.exists():
        return {}
    if any(_path_redirected(p) for p in (path.parent.parent, path.parent, path)) or not path.is_file():
        raise ValueError('query-aliases.json must be a regular vault-local file')
    with path.open('rb') as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError('query-aliases.json exceeds 64 KiB')
    aliases = load_json(raw)
    if not isinstance(aliases, dict) or not all(isinstance(word, str) and
            re.fullmatch(r'[a-z]{1,64}', _fold(word)) for pair in aliases.items() for word in pair):
        raise ValueError('query-aliases.json requires single-word dictation aliases')
    return {_fold(key): _fold(value) for key, value in aliases.items()}


TERM_DICTIONARY_SOURCE = 'knowledge/Sozluk.md'
TERM_DICTIONARY_CAP = 8          # words added per dictionary term, shared across all its lines
TERM_DICTIONARY_TOTAL_CAP = 16   # words added per query, whatever the number of terms
TERM_DICTIONARY_MAX_BYTES = 65536
TERM_DICTIONARY_MAX_LINES = 512
TERM_DICTIONARY_MAX_PARTS = 32   # distinct terms kept per line; the expansion walks a line per term


def _term_dictionary(records, superseded=frozenset()):
    """User term dictionary: lines like `- auth = kimlik dogrulama = login`, as stem sets.

    One bounded read of the eligible record, so visibility and exclusion rules apply to it like
    any note. A retired (archived, superseded, ...) or superseded dictionary is ignored, the same
    gates the default search applies to every note. A line keeps its first
    TERM_DICTIONARY_MAX_PARTS distinct terms; a repeated term adds nothing, so it is dropped.
    """
    for record in records:
        if (record.get('source') == TERM_DICTIONARY_SOURCE and record.get('id') not in superseded
                and _status_allowed(record, None)):
            break
    else:
        return []
    # A character is at least one byte: one more character than the limit tells a cut text apart.
    raw = str(record.get('text', ''))[:TERM_DICTIONARY_MAX_BYTES + 1].encode('utf-8')
    cut = raw[:TERM_DICTIONARY_MAX_BYTES]
    # A file saved with a UTF-8 BOM keeps it in the indexed text; it must not hide the first line.
    rows = cut.decode('utf-8', 'ignore').removeprefix('\ufeff').splitlines()
    if len(raw) > TERM_DICTIONARY_MAX_BYTES and not cut.endswith(b'\n'):
        rows = rows[:-1]  # the byte limit ended inside a line; a cut word is not a term
    lines = []
    for line in rows[:TERM_DICTIONARY_MAX_LINES]:
        line = line.strip()
        if line[:2] in ('- ', '* ') and '=' in line:
            seen_raw, seen, parts = set(), set(), []
            for raw_part in line[2:].split('='):
                raw_part = raw_part.strip()
                if raw_part in seen_raw:
                    continue
                seen_raw.add(raw_part)
                # Sorted: which words the caps keep must not depend on a process's set order.
                part = sorted(_tokens(raw_part) - STOPWORDS)
                key = tuple(part)
                if part and key not in seen:
                    seen.add(key)
                    parts.append(part)
                    if len(parts) == TERM_DICTIONARY_MAX_PARTS:
                        break
            lines.append(parts)
    return lines


def _dictionary_expansion(dictionary, terms, by_term=None):
    """Stems of the other terms on every dictionary line that holds a query term.

    Each matched dictionary term adds at most TERM_DICTIONARY_CAP words over all its lines
    together, and one query at most TERM_DICTIONARY_TOTAL_CAP, in dictionary order.
    by_term, when given, receives the kept words per query word they stand for.
    """
    taken = {}
    for parts in dictionary:
        for part in parts:
            if not terms.issuperset(part):
                continue
            words = taken.setdefault(frozenset(part), {})
            # A full term reads no further: the cap ends the walk instead of only the additions.
            for other in parts:
                if len(words) >= TERM_DICTIONARY_CAP:
                    break
                if other is part:
                    continue
                for token in other:
                    if token not in terms:
                        words[token] = None
                        if len(words) >= TERM_DICTIONARY_CAP:
                            break
    expanded = dict.fromkeys(token for words in taken.values() for token in words)
    kept = set(list(expanded)[:TERM_DICTIONARY_TOTAL_CAP])
    if by_term is not None:
        for part, words in taken.items():
            for term in part:
                by_term.setdefault(term, set()).update(kept.intersection(words))
    return kept


def _delivered_typo_corrections(query, records, typo_fixes, added_terms, vocabularies):
    """Explain only unique expansions that scored a delivered record and are visible in it."""
    unique = {term: next(iter(words)) for term, words in typo_fixes.items()
              if len(words) == 1 and words <= added_terms}
    if not unique or not records:
        return {}
    spellings = {target: set() for target in unique.values()}
    for record in records:
        scored = spellings.keys() & vocabularies[record["id"]]
        if not scored:
            continue
        text = record["text"]
        if record.get("text_truncated"):
            text = text.removesuffix(CONTEXT_MARKER)
        visible = [text] + [_delivered_text(record.get(key, "")) for key in ("title", "facts", "aliases")]
        for word in re.findall(r"[a-z0-9]+", _fold(" ".join(visible))):
            stem = _stem(word)
            if stem in scored:
                spellings[stem].add(word)
    # Report the folded spelling the reader can see, including any suffix.
    corrections = {}
    for word in re.findall(r"[a-z0-9]+", _fold(query)):
        forms = spellings.get(unique.get(_stem(word)))
        if forms and len(forms) == 1:
            corrections[word] = next(iter(forms))
    return corrections


# Pronouns and auxiliaries a prompt carries around its topic. Not retrieval stopwords (that list
# changes ranking); they only stay out of the automatic context's term coverage (#909).
_COVERAGE_FILLERS = _tokens(
    "i me we us you your he she they them their be been being am can could should would will shall "
    "may might must there here any some many much so if then than also just not as by into out up all "
    "use using need want often "
    "ben sen biz siz onlar da de ki gibi daha cok var ama fakat her hep sey neden niye nerede kac gerek lazim")
# A longer word is a pasted blob (hex calldata, bytecode, base64, a URL run), not a topic word;
# the same cap as a hyphenated name's joined spelling (_compound_spans).
_COVERAGE_WORD_MAX = 64


_WEB_LINK = re.compile(r"""(?<!\w)https?://[^\s<>"`\[\]()]+""", re.IGNORECASE)


def _link_topic(query, terms=frozenset()):
    """Keep a link as the topic unless the surrounding text has a topic of its own.

    For a mixed prompt, return the prose and the terms seen only inside links.
    This affects ranking and the optional coverage check, never candidate admission.
    """
    if "://" in query:
        prose = _WEB_LINK.sub(" ", query)
        if prose != query:
            words = _strict_query_tokens(prose)
            if len(_strict_terms(words - STOPWORDS - _COVERAGE_FILLERS)) >= 2:
                return prose, terms - _tokens(prose) if terms else frozenset()
    return query, frozenset()


_ATTACHED_CASE = re.compile(r"(?<=[a-z0-9])['’](?:[dt][ae]n?|y?[aeiu]|n?[iu]n|y?l[ae])\b(?![.-][a-z0-9])")


def _explicit_query_tokens(query):
    """Do not count an attached case ending as a second word, even for min_shared.

    A standalone duplicate in prose still counts. A pasted link that happens
    to repeat the ending cannot restore it as its own topic.
    """
    terms = _tokens(query)
    if "'" not in query and "’" not in query:
        return terms
    folded = _fold(_WEB_LINK.sub(" ", query))
    stripped = _ATTACHED_CASE.sub(" ", folded)
    if stripped == folded:
        return terms
    return terms - (_tokens(folded) - _tokens(stripped))


def _guess_weights(typo_fixes, fixes):
    """One missing word splits its vote across guesses. Exact terms keep full weight."""
    weights = {}
    for candidates in typo_fixes.values():
        for word in candidates & fixes:
            weights[word] = max(weights.get(word, 0), 1 / len(candidates))
    return weights


# A written day and month are a phrase. Only score literal adjacent words, never
# infer a date from a file timestamp or expand a search to include daily notes.
_NAMED_DAY = re.compile(
    r"(?<!\w)(0?[1-9]|[12][0-9]|3[01])[ \t]+"
    r"(ocak|[şs]ubat|mart|nisan|mayıs|haziran|temmuz|a[ğg]ustos|eyl[üu]l|ekim|kasım|aralık)"
    r"\b(?:[ \t]+([0-9]{4})\b)?", re.I)


def _named_day_hits(topic, ranked):
    """A single day/month mention can distinguish near-duplicate dated entries."""
    def standalone(m):
        return m.start() == 0 or m.string[m.start() - 1] not in "/.,-"

    topic = unicodedata.normalize("NFC", topic)
    match = _NAMED_DAY.search(topic)
    if not match or not standalone(match) or _NAMED_DAY.search(topic, match.end()):
        return frozenset()
    day, month, year = int(match[1]), _fold(match[2]), match[3]

    def mentions(text, limit):
        # A cut through a longer word must not create a word boundary.
        sample = unicodedata.normalize("NFC", text[:limit])
        probe = sample + text[limit:limit + 1]
        return any(m.end() <= len(sample) and standalone(m) and int(m[1]) == day
                   and _fold(m[2]) == month and (not year or m[3] == year)
                   for m in _NAMED_DAY.finditer(probe))

    return {r["id"] for _, r in ranked if mentions(str(r.get("title", "")), 160)
            or mentions(r["text"], 2048)}


def _link_weight(shared, link_terms):
    """Count an attached URL as at most one word's share of the lexical score."""
    count = len(link_terms.intersection(shared))
    return (len(shared) - count + 1) / len(shared) if count > 1 else 1.0


def query_term_coverage(query, records):
    """(terms, unmatched): a prompt's topical words and, in prompt order, those no record contains.

    The explicit context command's unmatched_terms rule (#768) for automatic context (#909):
    a word matches by its stem in the records' text, title, fact values and aliases as given
    (a clipped text counts only as far as it was clipped). The record's own project and its
    source's file name also count, without folders or extension (#930): retrieval matches the
    file name too, and both stand in the delivered record. Question wrappers, stopwords,
    pronouns and auxiliaries, single letters, short numbers and words over 64 characters (a
    pasted hex or base64 blob) are not terms, and one stem counts once. A hyphenated name (claude-mem, e-posta) is one term, as retrieval reads it
    (#430): a record holds it by its joined spelling or by every part that is a term itself.
    A possessive also counts as held by its short Turkish root (boyum by Boy, _query_roots),
    and two words on one root are one term ("boyum boyun").
    This is lexical coverage only: a synonym, a clipped tail or a scope filter also leaves a
    word unmatched.
    """
    covered = set()
    for record in records:
        pieces = [_delivered_text(record.get(key, ''))
                  for key in ('text', 'title', 'facts', 'aliases', 'project')]
        source = record.get('source')
        if isinstance(source, str) and source.strip():
            # Match retrieval's filename-stem salience without counting generic folders or .md.
            stem = Path(source).stem.strip()
            if stem:
                pieces.append(stem)
        covered.update(_tokens(' '.join(pieces)))

    def is_term(stem):
        return stem not in STOPWORDS and stem not in _COVERAGE_FILLERS and _strict_terms({stem})

    # Repeated host/path words on unrelated links must not satisfy a topical question.
    prose, _ = _link_topic(query or '')
    text = _fold(strip_query_fillers(prose))
    spans = list(_compound_spans(text))
    terms, unmatched, seen, at = [], [], set(), 0
    for match in re.finditer(r'[a-z0-9]+', text):
        while at < len(spans) and spans[at][1] <= match.start():
            at += 1
        if at < len(spans) and spans[at][0] < match.end():
            start, end, joined, parts = spans[at]
            if match.start() > start:
                continue  # a later part of a name already counted
            word, stem = text[start:end].replace('\u2010', '-'), _stem(joined)
            needed = [part for part in map(_stem, parts) if is_term(part)]
            if not needed:
                continue  # every part is a wrapper, a single letter or a short number
            found = stem in covered or all(part in covered for part in needed)
            keys, own = {stem, *needed}, {stem}
        else:
            word, stem = match.group(), _stem(match.group())
            if len(word) > _COVERAGE_WORD_MAX or not is_term(stem):
                continue
            # A possessive meets its short root as in _query_roots (boyum -> Boy); the
            # delivered records stand in for the frequency check retrieval already passed.
            root = None if stem in _WHOLE_WORDS else _short_root(stem)
            if root in _PRONOUN_ROOTS or root in STOPWORDS:
                root = None
            found = stem in covered or root in covered
            keys = own = {stem, root} - {None}
        if not own.isdisjoint(seen):
            continue
        seen.update(keys)
        terms.append(word)
        if not found:
            unmatched.append(word)
    return terms, unmatched


# bu and su are stopwords; their oblique stem (bunu, sunun, bunlar -> bun) is not a topic either.
_PRONOUN_ROOTS = frozenset(("bun", "sun"))

# Nouns made from a verb with -Im/-Um look like a possessive on the verb (durum, dur + um).
# Note frequency cannot tell them apart: a vault may say dur or ver in more notes than durum
# or verim, so these never fall back to the verb.
_WHOLE_WORDS = _tokens("durum kurum verim yazım yapım seçim bölüm sürüm doğum yorum konum tutum biçim "
                       "bilim geçim kesim satım giyim dikim dönüm çözüm basım takım tanım çekim döküm "
                       "dolum yayım ölçüm")


def _query_roots(terms, frequency, ignored=frozenset()):
    """Query term -> the shorter root (_short_root) it also matches.

    A root joins only where more notes use it than the inflected word: boyum is rare beside
    boy. A noun of its own (_WHOLE_WORDS) keeps matching itself only, however common its verb.
    frequency(stem) is the number of notes that use the stem. A term still counts once, and a
    root serves one term only: "boyum boyun" must not pass the two-word gate on one "Boy".
    """
    alternatives = {}
    for term in sorted(terms):
        root = None if term in _WHOLE_WORDS else _short_root(term)
        if (root and root not in terms and root not in ignored and root not in _PRONOUN_ROOTS
                and root not in alternatives.values() and frequency(root) > frequency(term)):
            alternatives[term] = root
    return alternatives


def _query_compounds(query, terms, *, prefer_topic=False):
    """(terms, {term: joined stem}): a query's hyphenated names as alternatives (#430).

    A note counts a hyphenated name joined as well (_token_counts). In a query the joined
    stem is no term of its own: it stands in for the name's first part that is still a term,
    in a note without that part, so claude-mem still meets claudemem. A hyphenated word then
    never counts for more terms than its remaining parts: "e-posta" shares one term with a
    note about an e-posta, not posta and eposta, and one word cannot pass the two-term gate.
    Parts that were all dropped (stopwords, single letters, short numbers) leave nothing.
    """
    text = _fold(query)
    compounds = list(_compounds(text))
    if not compounds:
        return terms, {}
    written = {_stem(word) for word in re.findall(r"[a-z0-9]+", text)}
    terms, alternatives = set(terms), {}
    for joined, parts in compounds:
        joined = _stem(joined)
        if joined in written or joined not in terms:
            continue  # also written whole, already handled, or ignored like a project word
        terms.discard(joined)
        usable = [part for part in map(_stem, parts) if part in terms and part not in alternatives]
        if usable:
            # In explicit search "e" survives. Credit "eposta" to "posta"
            # just as in strict search, not to the single-letter prefix.
            topical = _strict_terms(usable) if prefer_topic else set()
            part = next((term for term in usable if term in topical), usable[0])
            alternatives[part] = joined
    return terms, alternatives


def _fold_query_roots(term_counts, terms, ignored, compounds=None, *, related_counts=()):
    """Count each note's _query_roots occurrences under the query term, in place.

    compounds (_query_compounds) fold the same way where neither the term nor its root is in the note.
    """
    term_counts = list(term_counts)
    alternatives = _query_roots(terms, lambda token: sum(1 for counts in term_counts if token in counts), ignored)
    for counts in chain(term_counts, related_counts):
        for term, root in alternatives.items():
            if root in counts:
                counts[term] += counts.pop(root)
        for term, joined in (compounds or {}).items():
            if term not in counts and joined in counts:
                counts[term] = counts.pop(joined)


# Conventional Unicode hyphens/dashes and compatibility forms of ASCII hyphen.
# Keep this filename-only: mathematical minus and arbitrary punctuation are not prefixes.
_NAME_SEPARATORS = str.maketrans({c: " " for c in "-_\u2010\u2011\u2012\u2013\u2014\u2015\ufe63\uff0d"})


_H1_HEADING = re.compile(r"^[ ]{0,3}#[ \t]+([^\r\n]+)", re.M)


def _name_candidates(record):
    """Candidate names for title-salience matching (#354): title (or H1), stem, stripped stem, aliases."""
    candidates = []
    raw_title = record.get("title")
    title = raw_title.strip() if isinstance(raw_title, str) else ""
    if title:
        candidates.append(title[:160])
    else:
        text = record.get("text")
        if isinstance(text, str) and "#" in text[:400]:
            m = _H1_HEADING.search(text[:400])
            if m:
                h1 = m.group(1).rstrip(" \t#").strip()
                if h1:
                    candidates.append(h1[:160])
    source = str(record.get("source") or "").strip()
    if source:
        stem = Path(source).stem.translate(_NAME_SEPARATORS).strip()
        if stem:
            candidates.append(stem[:160])
            stripped = re.sub(r"^[0-9]+[ \t\-_]+", "", stem).strip()
            if stripped and stripped != stem:
                candidates.append(stripped[:160])
    aliases = record.get("aliases", [])
    if isinstance(aliases, list):
        for a in aliases[:32]:
            if isinstance(a, str) and a.strip():
                candidates.append(a.strip()[:160])
    return candidates


_STOCK_RULE_TITLE_TERMS = _tokens("kural kurallar")
_STOCK_RULE_HEADING = re.compile(r"^[ ]{0,3}#{1,6}[ \t]+(?:kural|kurallar)(?:[ \t]+#+)?[ \t]*\r?$", re.I | re.M)
NAME_GENERIC_TERMS = _tokens("durum proje projeler not notlar karar kararlar arsiv sablon genel ozet guncel") | _STOCK_RULE_TITLE_TERMS


def _name_match_score(record, terms):
    """Salience signal when query terms contain all meaningful words of a note's name (#354).

    Returns the number of matching name terms (higher = more specific title match),
    or 0 if no candidate name is fully covered by the query terms.
    """
    if not terms:
        return 0
    best_score = 0
    for cand in _name_candidates(record):
        # Parts only: a joined hyphenated name must not demand that the query hyphenate too.
        cand_tokens = _tokens(cand.translate(_NAME_SEPARATORS)) - STOPWORDS
        meaningful = {t for t in cand_tokens if len(t) >= 2}
        if meaningful and meaningful - NAME_GENERIC_TERMS and meaningful.issubset(terms):
            if len(meaningful) > best_score:
                best_score = len(meaningful)
    return best_score


# These words do not distinguish a general title from a more specific
# result. Unlike retrieval stopwords they do not change admission or BM25.
_LOOKUP_WORDS = NAME_GENERIC_TERMS | _COVERAGE_FILLERS | _tokens(
    "open read describe explain file files document documents note notes summary information "
    "aç oku göster belge belgesi belgesini dosya dosyası dosyasını notu notunu "
    "hakkında ilgili konusunda bilgi ver anlat açıkla")


def _detail_terms(terms):
    return _strict_terms(terms - _LOOKUP_WORDS)


def _specific_names(names, matches, wanted):
    """A general title cannot settle a more specific question.

    Keep the normal title bonus unless an admitted result covers every term
    and the title's own result misses at least two. A lone extra word may
    simply be conversational. This affects ranking, never admission.
    """
    if not names or wanted < 3 or wanted not in matches.values():
        return names
    return {key: score for key, score in names.items() if matches.get(key, wanted) >= wanted - 1}


def receipt_forgotten(vault, digest):
    """Read the identity-only marker without depending on the optional receipt CLI."""
    folder = vault / 'receipts'
    try:
        parent = folder.lstat()
        if not stat.S_ISDIR(parent.st_mode) or getattr(parent, 'st_reparse_tag', 0):
            raise ValueError('Redirected or non-directory receipts path')
        marker = (folder / (digest + '.forgotten')).lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(marker.st_mode) or getattr(marker, 'st_reparse_tag', 0)
            or marker.st_size or marker.st_nlink != 1):
        raise ValueError('Invalid receipt deletion marker')
    return True


def inside_nested_checkout(root, target):
    """Check a resolved target already proven inside root for an intervening checkout."""
    if os.name == "posix":
        # Both arguments are canonical. Walk exactly the components beneath
        # the vault, including a .git file, directory or dangling symlink.
        name, boundary = os.fspath(target), len(os.fspath(root))
        cut = name.rfind("/")
        while cut > boundary:
            if os.path.lexists(name[:cut] + "/.git"):
                return True
            cut = name.rfind("/", 0, cut)
        return False
    if target == root:
        return False
    for folder in target.parents:
        if folder == root:
            break
        if os.path.lexists(folder / '.git'):
            return True
    return False


def _path_redirected(path):
    """Symlinks and Windows reparse points require a fresh realpath check."""
    try:
        info = os.lstat(path)
    except OSError:
        # Let the original resolver/type check decide missing or inaccessible paths.
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0))


class ContextDeadlineExceeded(Exception):
    """The hook ran out of time before it could verify and rank a complete pool."""


_context_deadline = ContextVar("context_deadline", default=None)


def _check_deadline():
    deadline = _context_deadline.get()
    if deadline is not None and time.monotonic() >= deadline:
        raise ContextDeadlineExceeded


@contextmanager
def _context_budget(deadline):
    """Bound blocking reads too, without taking over another caller's alarm."""
    import signal
    import threading

    def expired(*_):
        raise ContextDeadlineExceeded

    token = _context_deadline.set(deadline)
    armed = False
    try:
        _check_deadline()
        if (hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread()
                and signal.getsignal(signal.SIGALRM) == signal.SIG_DFL
                and not any(signal.getitimer(signal.ITIMER_REAL))):
            signal.signal(signal.SIGALRM, expired)
            armed = True
            signal.setitimer(signal.ITIMER_REAL, max(0.001, deadline - time.monotonic()))
        yield
        _check_deadline()
    finally:
        if armed:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
        _context_deadline.reset(token)


class ReadBudgetExceeded(Exception):
    """A bounded read (MemoryStore._eligible max_read) would pass its budget."""


def _spelling_key(text):
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())


def same_vault_spelling(bound, root):
    """True when a recorded vault path and this one are the same folder spelled differently.

    A case-insensitive or normalization-insensitive volume (APFS, NTFS) answers to `Kasa` and
    `kasa`, or to the NFC and NFD forms of one name, and Path.resolve() keeps whichever spelling
    it was given. Only letter case and Unicode form may differ, and the file system must agree
    that both name one directory: a moved vault, or one reached through a link under another
    name, still needs the installer's explicit --rebind-state."""
    if bound == root:
        return True
    if not isinstance(bound, str) or not isinstance(root, str) or "\0" in bound:
        return False
    if _spelling_key(bound) != _spelling_key(root):
        return False
    try:
        return os.path.samefile(bound, root)
    except (OSError, ValueError):
        return False


def _check_record_depth(record, label="record"):
    """ValueError when objects and lists nest deeper than MAX_RECORD_DEPTH (the record is level 1).

    Iterative, so the answer does not depend on the caller's stack, and a self-referencing
    value ends at the bound instead of looping.
    """
    stack = [(record, 1)]
    while stack:
        value, depth = stack.pop()
        if depth > MAX_RECORD_DEPTH:
            raise ValueError("%s nested too deeply (at most %d levels)" % (label, MAX_RECORD_DEPTH))
        children = value.values() if isinstance(value, dict) else value
        stack.extend((child, depth + 1) for child in children if isinstance(child, (dict, list, tuple)))




def _interleave_rankings(primary, alternate):
    """Merge by rank, primary first at each rank. The first occurrence owns the excerpt."""
    ranked, wording_by_id, terms_by_id = [], {}, {}
    primary_items, primary_query, primary_terms = primary
    other_items, other_query, other_terms = alternate
    for left, right in zip_longest(primary_items, other_items):
        for item, query, terms in ((left, primary_query, primary_terms), (right, other_query, other_terms)):
            if item is None:
                continue
            weight, record = item
            rid = record["id"]
            if rid in wording_by_id:
                continue
            ranked.append((weight, record))
            wording_by_id[rid], terms_by_id[rid] = query, terms
    return ranked, wording_by_id, terms_by_id


# A rejected claim is proposed again when the new text restates most of it. Coverage is
# measured on the rejected statement, not on the new text, so a proposal that wraps the
# old claim in extra context is still caught. Both constants are pinned by tests.
REJECTED_MIN_SHARED = 2
REJECTED_MIN_COVERAGE = 0.6
# A title is a topic label more often than a claim: "Kahve tercihi" would otherwise match
# any new claim that names the same topic, including the user's own correction.
REJECTED_MIN_TITLE_TERMS = 3


def rejected_matches(store, text, project, audience="internal", limit=4):
    """Rejected inference/preference records in scope that the text restates.

    Lexical and local: no model call, no write. The comparison uses _tokens, so casing,
    Unicode form and Turkish suffixes normalize the same way on both sides. A record is
    compared by its title and by its text separately, and the better coverage counts.
    Only identities are returned; the rejected text and reason never leave this function,
    so they cannot reach context or an advisor request.
    """
    if (not isinstance(text, str) or not isinstance(project, str) or not project.strip() or
            type(limit) is not int or limit < 0):
        raise ValueError("invalid rejected match query")
    ignored = STOPWORDS | _tokens(project)
    claim = _tokens(text) - ignored
    if not claim:
        return []
    records, _ = store._eligible(audience, project, rejected_only=True)
    matches = []
    for record in records:
        coverage = 0.0
        for statement, minimum in ((str(record.get("title", "")), REJECTED_MIN_TITLE_TERMS), (record["text"], 0)):
            terms = _tokens(statement) - ignored
            if len(terms) < minimum:
                continue
            shared = len(claim & terms)
            if shared >= REJECTED_MIN_SHARED:
                coverage = max(coverage, shared / len(terms))
        if coverage >= REJECTED_MIN_COVERAGE:
            matches.append((coverage, record))
    matches.sort(key=lambda item: (-item[0], item[1]["id"]))
    return [{"record_id": record["id"], "source": record["source"],
             "rejected_at": record.get("rejected_at"), "coverage": round(coverage, 3)}
            for coverage, record in matches[:limit]]

CONTEXT_MARKER = " [truncated]"
CONTEXT_SHARE_MODES = ("top", "balanced")
MIN_CONTEXT_TEXT = 150     # smallest excerpt of a source that is worth a slot
LIST_SNIPPET_CHARS = 150   # compact candidate snippet cap for `context --list` (#974)
SHORT_CONTEXT_TEXT = 500   # a short source is reserved whole when it fits, else like a long one
TOP_CONTEXT_TEXT = 1100    # the best source keeps at least this much: one passage window (#83)
TOP_CONTEXT_SHARE = 0.4    # ... or this share of the budget, whichever is larger
BALANCED_MIN_TEXT = 1000   # balanced sharing (#975) only while every clipped source keeps this much
_SNIPPET_TOKEN = re.compile(r"[^\W_]+(?:[-\u2010][^\W_]+)*", re.UNICODE)


class PackedContext(dict):
    """Packed context that remembers its unclipped sources in rank order.

    The attribute is never serialized (json sees a plain dict), so render_context can
    re-pack for the hook envelope from the originals instead of clipping a clip, and a
    source dropped there returns its share to the better sources. `wider` holds the wider
    version of a record (see pack_widened) that a later pack may use if its budget has room.
    """
    sources = ()
    wider = {}
    extensions = {}
    evidence = {}
    query = None
    project = None
    share = "top"
    scores = None


def _locate_matching_passage(text, query, project=None):
    """Locate the span (start, end) of the block matching query terms best, or None."""
    if not query or not isinstance(query, str) or not text:
        return None
    try:
        from vesper.blocks import split_blocks
        ignored = STOPWORDS | _tokens(project or '')
        terms = _strict_terms(_tokens(query) - ignored)
        if not terms:
            terms = _tokens(query) - ignored
        if not terms:
            return None
        blocks = split_blocks(text)
        if not blocks or not any(head for head, _, _ in blocks):
            return None
        vocabulary = _tokens(text)
        roots = _query_roots(terms, lambda token: int(token in vocabulary), ignored)

        def overlap(value):
            tokens = _tokens(value)
            return sum(term in tokens or roots.get(term) in tokens for term in terms)

        best_score = 0
        best_span = None
        for head, start, end in blocks:
            score = overlap(head + ' ' + text[start:end] if head else text[start:end])
            if score > best_score:
                best_score = score
                best_span = (start, end)
        if best_score > 0:
            return best_span
    except Exception:
        pass
    return None


def _clip_to(record, citation, room, query=None, project=None):
    """Text slice whose serialized record+citation fits in room, centered on match or prefix."""
    text, best = record["text"], None
    span = _locate_matching_passage(text, query, project) if query else None
    center = (span[0] + span[1]) // 2 if span else 0
    low, high = 0, len(text)
    while low <= high:  # JSON escaping only grows with the slice length, so bisection is exact
        middle = (low + high) // 2
        if span is None:
            candidate_text = text[:middle] + CONTEXT_MARKER
        else:
            half = middle // 2
            start = max(0, min(center - half, len(text) - middle))
            end = start + middle
            candidate_text = text[start:end] + CONTEXT_MARKER
        candidate = dict(record, text=candidate_text, text_truncated=True)
        if len(_json(candidate)) + len(_json(citation)) <= room:
            best, low = candidate, middle + 1
        else:
            high = middle - 1
    return best


def _clipped_size(record, citation, chars):
    """Serialized size of record+citation with the first `chars` characters, or whole if shorter."""
    full = len(_json(record)) + len(_json(citation))
    if len(record["text"]) <= chars:
        return full
    return min(full, len(_json(dict(record, text=record["text"][:chars] + CONTEXT_MARKER, text_truncated=True)))
               + len(_json(citation)))


def _dominant_top_score(s0, s1):
    """True when rank 1 clearly dominates rank 2, so balanced sharing falls back to top."""
    if (isinstance(s0, bool) or isinstance(s1, bool)
            or not isinstance(s0, (int, float)) or not isinstance(s1, (int, float))):
        return False
    if not (math.isfinite(s0) and math.isfinite(s1)):
        return False
    return (s1 > 0 and s0 >= 2.0 * s1) or (s0 > 0 and s1 <= 0)


# A line of Obsidian tags (#gorev #acil) is not a heading, which has a space after its #s.
_TAG_LINE = re.compile(r"#[^\s#]+(?:\s+#[^\s#]+)*")


def _naming_lines(text):
    """Stripped lines of a note body that can name it: not blank, not only tags."""
    for line in text.splitlines():
        line = line.strip()
        if line and not _TAG_LINE.fullmatch(line):
            yield line


def _list_title(record):
    """Readable candidate title: explicit frontmatter title, first H1 heading, or filename stem."""
    title = record.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    text = record.get("text")
    if isinstance(text, str):
        from vesper.blocks import _heading
        heading = _heading(next(_naming_lines(text), ""))
        if heading and heading[0] == 1 and heading[1]:
            return heading[1][:160]
    source = record.get("source")
    if isinstance(source, str) and source:
        return Path(source).stem
    return ""


def _list_snippet(text, query=None, max_chars=LIST_SNIPPET_CHARS, project=None, terms=None):
    """Return (snippet, truncated) centered on the densest matched query span, bounded to max_chars."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    if len(text) <= max_chars:
        return text, False
    ignored = STOPWORDS | _tokens(project or "")
    if terms is None:
        match_terms = _tokens(query) - ignored if isinstance(query, str) and query else set()
    else:
        match_terms = set(terms) - ignored
    best_span = None
    inner = max(1, max_chars - 6)
    if match_terms:
        vocab = _tokens(text)
        roots = _query_roots(match_terms, lambda token: int(token in vocab), ignored)
        match_stems = match_terms | set(roots.values())
        hits = []
        for match in _SNIPPET_TOKEN.finditer(text):
            folded = _fold(match.group())
            parts = re.findall(r"[a-z0-9]+", folded)
            matched_any = False
            for part in parts:
                stem = _stem(part)
                if stem in match_stems:
                    hits.append((match.start(), match.end(), stem))
                    matched_any = True
            if not matched_any and len(parts) > 1:
                joined = "".join(parts)
                if len(joined) <= 64 and not joined.isdigit():
                    stem = _stem(joined)
                    if stem in match_stems:
                        hits.append((match.start(), match.end(), stem))
        if hits:
            counts = Counter()
            left = 0
            best_score = (0, 0)
            for right, (_rstart, rend, rstem) in enumerate(hits):
                counts[rstem] += 1
                while left < right and rend - hits[left][0] > inner:
                    lstem = hits[left][2]
                    counts[lstem] -= 1
                    if counts[lstem] == 0:
                        del counts[lstem]
                    left += 1
                score = (len(counts), right - left + 1)
                if score > best_score:
                    best_score = score
                    best_span = (hits[left][0], rend)
    if best_span is None:
        win_start = 0
        win_end = min(len(text), max(1, max_chars - 3))
        if win_end < len(text) and not text[win_end].isspace():
            space = max(text.rfind(" ", win_start, win_end), text.rfind("\n", win_start, win_end),
                        text.rfind("\t", win_start, win_end))
            if space > win_start + (win_end - win_start) // 2:
                win_end = space
    else:
        span_start, span_end = best_span
        center = (span_start + span_end) // 2
        win_start = max(0, min(center - inner // 2, len(text) - inner))
        win_end = min(len(text), win_start + inner)
        if win_start == 0:
            win_end = min(len(text), max(1, max_chars - 3))
        elif win_end == len(text):
            win_start = max(0, len(text) - max(1, max_chars - 3))
        if win_start > 0 and not text[win_start - 1].isspace() and not text[win_start].isspace():
            space = win_start
            while space < span_start and not text[space].isspace():
                space += 1
            if space < span_start:
                while space < span_start and text[space].isspace():
                    space += 1
                win_start = space
        if win_end < len(text) and not text[win_end - 1].isspace() and not text[win_end].isspace():
            space = max(text.rfind(" ", span_end, win_end), text.rfind("\n", span_end, win_end),
                        text.rfind("\t", span_end, win_end))
            if space >= span_end:
                win_end = space
    body = " ".join(text[win_start:win_end].split())
    if not body:
        body = " ".join(text.split())
        win_start = 0
        win_end = len(text) - 1
    prefix = "..." if text[:win_start].strip() else ""
    suffix = "..." if text[win_end:].strip() else ""
    room = max(0, max_chars - len(prefix) - len(suffix))
    if len(body) > room:
        body = body[:room].rstrip()
    return prefix + body + suffix, True


def pack_list_context(records, limit=20, budget_chars=8000, stale_count=0, query=None, project=None,
                      *, snippet_chars=LIST_SNIPPET_CHARS, terms=None):
    """Pack compact candidate records up to `limit` independently of full-text `budget_chars` (#974).

    Heavy index bookkeeping and redundant top-level citations are omitted because every record
    already carries its own `id`, `source`, `title`, `score`, short centered `text` snippet,
    and `text_truncated` flag.
    """
    if type(limit) is not int or limit < 0 or type(budget_chars) is not int or budget_chars < 0:
        raise ValueError("invalid budget")
    if type(snippet_chars) is not int or snippet_chars <= 0:
        raise ValueError("invalid snippet budget")
    selected, sources = [], []
    used, clipped_any = 0, False
    for record in records[:limit]:
        raw_text = record.get("text", "")
        match_terms = terms[record["id"]] if isinstance(terms, dict) else terms
        snippet, snippet_clipped = _list_snippet(raw_text, query=query, max_chars=snippet_chars,
                                                 project=project, terms=match_terms)
        is_truncated = bool(snippet_clipped or record.get("text_truncated"))
        score_raw = record.get("score")
        score = round(float(score_raw), 3) if isinstance(score_raw, (int, float)) and type(score_raw) is not bool else 0.0
        item = {
            "id": record["id"],
            "source": record["source"],
            "title": _list_title(record),
            "score": score,
            "text": snippet,
            "text_truncated": is_truncated,
        }
        kind = record.get("kind")
        if kind and kind != "note":
            item["kind"] = kind
        if record.get("status"):
            item["status"] = record["status"]
        if record.get("project"):
            item["project"] = record["project"]
        selected.append(item)
        sources.append(record)
        clipped_any = clipped_any or is_truncated
        used += len(_json(item))
    omitted = len(records) - len(selected)
    packed = PackedContext({
        "records": selected,
        "abstained": not selected,
        "truncated": bool(omitted) or clipped_any,
        "omitted_count": omitted,
        "used_chars": used,
        "budget_chars": budget_chars,
        "stale_count": stale_count,
        "list_mode": True,
    })
    packed.sources = tuple(sources)
    packed.query = query
    packed.project = project
    return packed


def pack_context(records, limit=5, budget_chars=8000, stale_count=0, query=None, project=None,
                 share="top", scores=None, list_mode=False):
    """Pack successfully delivered sources, not a prefix of attempted candidates.

    An oversized metadata record cannot consume a source slot. Text may be clipped,
    never identity/citation fields. used_chars measures compact record+citation JSON;
    render_context additionally accounts for the complete hook envelope.

    Budget is reserved before it is spent (#79). In default `top` mode, the best source
    first keeps the larger of TOP_CONTEXT_TEXT characters and TOP_CONTEXT_SHARE of the
    budget, so a passage (#83) reaches a small prompt whole and a long note keeps a real
    excerpt. Every further source in rank order then reserves its floor (its first
    MIN_CONTEXT_TEXT characters, or all of a short text when that fits); a source whose
    floor does not fit is skipped without consuming a slot. What is left goes back in
    rank order.

    In `balanced` mode (#975), unless rank 1 clearly dominates rank 2 (falling back to
    `top`), each admitted source reserves its floor first and remaining text budget is
    distributed evenly via iterative water-filling so short notes redistribute unused
    characters to longer notes without ever exceeding budget_chars. When an even share
    would leave a clipped source fewer than BALANCED_MIN_TEXT characters, it falls back
    to `top` as well.
    Reservations are exact serialized sizes, JSON escaping included, so an admitted
    source is never dropped later and one long note can no longer starve the rest.
    """
    if type(limit) is not int or limit < 0 or type(budget_chars) is not int or budget_chars < 0 or type(list_mode) is not bool:
        raise ValueError("invalid budget")
    if list_mode:
        return pack_list_context(records, limit=limit, budget_chars=budget_chars, stale_count=stale_count,
                                 query=query, project=project)
    if share not in CONTEXT_SHARE_MODES:
        raise ValueError("share must be 'top' or 'balanced'")
    if scores is not None and len(scores) != len(records):
        raise ValueError("scores must match records length")
    if share == "balanced":
        admitted, reserved = [], 0
        for idx, record in enumerate(records):
            if len(admitted) >= limit:
                break
            citation = {"id": record["id"], "source": record["source"]}
            full = len(_json(record)) + len(_json(citation))
            floor = _clipped_size(record, citation, MIN_CONTEXT_TEXT)
            if reserved + floor > budget_chars:
                continue
            score = scores[idx] if scores is not None else None
            admitted.append([record, citation, full, floor, score])
            reserved += floor
        if (scores is not None and len(admitted) >= 2
                and (not isinstance(query, dict) or query[admitted[0][0]["id"]] == query[admitted[1][0]["id"]])
                and _dominant_top_score(admitted[0][4], admitted[1][4])):
            return pack_context(records, limit, budget_chars, stale_count,
                                query=query, project=project, share="top")
        spare = budget_chars - reserved
        # Iterative water-filling over remaining text room above each record's floor:
        # short notes saturate cleanly and redistribute unused characters to longer notes.
        active = [item for item in admitted if item[3] < item[2]]
        while spare > 0 and active:
            even = spare // len(active)
            rem = spare % len(active)
            if even == 0:
                for item in active[:rem]:
                    item[3] += 1
                    spare -= 1
                break
            saturated = False
            next_active = []
            for item in active:
                need = item[2] - item[3]
                if need <= even:
                    item[3] = item[2]
                    spare -= need
                    saturated = True
                else:
                    next_active.append(item)
            if not saturated:
                for pos, item in enumerate(active):
                    give = even + (1 if pos < rem else 0)
                    item[3] += give
                    spare -= give
                break
            active = next_active
        # An even share is only worth it while every clipped source still keeps a real excerpt.
        # Below that, a narrow budget or a wide --limit cuts every source to a stub and the best
        # one loses the window top mode keeps for it, so balanced behaves as top instead.
        if any(item[3] < item[2] and item[3] < _clipped_size(item[0], item[1], BALANCED_MIN_TEXT)
               for item in admitted):
            return pack_context(records, limit, budget_chars, stale_count,
                                query=query, project=project, share="top")
    else:
        admitted, reserved, protected = [], 0, 0
        for idx, record in enumerate(records):
            if len(admitted) >= limit:
                break
            citation = {"id": record["id"], "source": record["source"]}
            full = len(_json(record)) + len(_json(citation))
            floor = _clipped_size(record, citation, MIN_CONTEXT_TEXT)
            claim = full if len(record["text"]) <= SHORT_CONTEXT_TEXT else floor
            if reserved + claim > budget_chars - protected:
                claim = floor
            if reserved + claim > budget_chars - protected:
                continue
            score = scores[idx] if scores is not None else None
            admitted.append([record, citation, full, claim, score])
            reserved += claim
            if len(admitted) == 1:
                keep = max(_clipped_size(record, citation, TOP_CONTEXT_TEXT), int(budget_chars * TOP_CONTEXT_SHARE))
                protected = max(0, min(full, keep, budget_chars) - claim)
        spare = budget_chars - reserved
        for item in admitted:
            extra = min(spare, item[2] - item[3])
            item[3] += extra
            spare -= extra
    selected, citations, sources, selected_scores = [], [], [], []
    used, carry, clipped_any = 0, 0, False
    for record, citation, full, allocation, score in admitted:
        room = allocation + carry
        source = record
        if full > room:
            wording = query[record["id"]] if isinstance(query, dict) else query
            record = _clip_to(record, citation, room, query=wording, project=project)
            if record is None:  # unreachable while room >= floor; never overspend
                carry = room
                continue
        size = len(_json(record)) + len(_json(citation))
        carry = room - size
        selected.append(record)
        sources.append(source)
        citations.append(citation)
        selected_scores.append(score)
        clipped_any = clipped_any or bool(record.get("text_truncated"))
        used += size
    omitted = len(records) - len(selected)
    packed = PackedContext({"records": selected, "citations": citations, "abstained": not selected,
                            "truncated": bool(omitted) or clipped_any, "omitted_count": omitted,
                            "used_chars": used, "budget_chars": budget_chars, "stale_count": stale_count})
    packed.sources = tuple(sources)
    packed.query = query
    packed.project = project
    packed.share = share
    packed.scores = tuple(selected_scores) if scores is not None else None
    return packed


def pack_widened(records, wider, limit=5, budget_chars=8000, stale_count=0, *, extensions=None,
                 query=None, project=None, share="top", scores=None, list_mode=False):
    """pack_context, then each wholly delivered record may take its wider version (id -> record)
    from the room every record left over, in rank order.

    A wider version (a second passage of the same note) never cuts another record short: it is
    used whole or not at all, and only once each record's own text fits. A value may also be
    a list of alternatives, in preference order; only the first whole one that fits is used.
    The result's sources stay the narrow originals and .wider is kept, so every later pack
    (the advisor's or the final envelope's) decides again at its own budget.
    """
    if type(list_mode) is not bool:
        raise ValueError("invalid budget")
    if list_mode:
        return pack_list_context(records, limit=limit, budget_chars=budget_chars, stale_count=stale_count,
                                 query=query, project=project)
    packed = pack_context(records, limit, budget_chars, stale_count, query=query, project=project,
                          share=share, scores=scores)
    widened, spare, chosen = False, budget_chars - packed["used_chars"], list(records)
    whole = {r["id"] for r, s in zip(packed["records"], packed.sources) if r["text"] == s["text"]}
    for position, record in enumerate(records):
        broader = wider.get(record["id"])
        if broader is None or record["id"] not in whole:
            continue
        alternatives = broader if isinstance(broader, (list, tuple)) else [broader]
        for alternative in alternatives:
            extra = len(_json(alternative)) - len(_json(record))
            if extra <= spare:
                chosen[position], spare, widened = alternative, spare - extra, True
                break
    if widened:
        packed = pack_context(chosen, limit, budget_chars, stale_count, query=query, project=project,
                              share=share, scores=scores)
    # Optional source/section context spends only what the existing passage
    # policy left over. Reserve every source's original second passage first;
    # a rich first source must not displace a later source's answering passage.
    if extensions:
        spare = budget_chars - packed['used_chars']
        chosen = list(packed['records'])
        extended = False
        for position, record in enumerate(chosen):
            for alternative in extensions.get(record['id'], ()):
                extra = len(_json(alternative)) - len(_json(record))
                if extra <= spare:
                    chosen[position], spare = alternative, spare - extra
                    extended = True
                    break
        if extended:
            prior = packed
            packed = pack_context(chosen, len(chosen), budget_chars, stale_count, query=query, project=project,
                                  share=prior.share, scores=prior.scores)
            packed['omitted_count'] = prior['omitted_count']
            packed['truncated'] = packed['truncated'] or bool(prior['omitted_count'])
    by_id = {r["id"]: r for r in records}
    packed.sources = tuple(by_id[s["id"]] for s in packed.sources)
    packed.wider = dict(wider)
    packed.extensions = dict(extensions or {})
    return packed














# Index bookkeeping the reader does not need: source hashes and revisions verify freshness,
# created/modified are file dates beside updated_at, and the rest are defaults. Each costs every
# delivered record its share of the budget, so the envelope leaves them out and the note text
# keeps that room. A reader that needs a revision (task-update) reads it with `vesper.py context`.
# local_feedback is reserved for local votes and can never come from a note.
_BOOKKEEPING = ("source_sha256", "revision", "created", "modified", "visibility", "supersedes", "workspace_readers",
                "local_feedback")
_DEFAULTS = {"kind": "note", "facts": {}, "project": None}


def _delivery_view(record):
    """The part of a record the reader is shown; identity, citation and text stay whole."""
    return {k: v for k, v in record.items()
            if k not in _BOOKKEEPING and not (k in _DEFAULTS and v == _DEFAULTS[k])}


def render_context(context, budget_chars, prefix="", suffix=""):
    """Serialize a complete context within the delivery budget; never slice JSON.

    Return the delivered projection as well so continuity cannot remember an omitted
    source. Auxiliary receipt text yields to complete source identities and citations.
    The envelope carries _delivery_view records; the projection keeps the full records
    (clipped like the envelope), since continuity and dedupe identify sources by revision.
    """
    if type(budget_chars) is not int or budget_chars < 0:
        raise ValueError("invalid budget")
    records = context.get("records", [])
    sources = getattr(context, "sources", ())
    if len(sources) == len(records) and all(s["id"] == r["id"] for s, r in zip(sources, records)):
        records = list(sources)  # re-clip the envelope from the originals, not from a clip
    full = {r["id"]: r for r in records}
    wider = getattr(context, "wider", {})
    extensions = getattr(context, "extensions", {})

    local_feedback = getattr(context, "local_feedback", {})

    def delivery(record):
        # Annotate before packing, so a warning is inseparable from the visible source.
        view = _delivery_view(record)
        verdict = local_feedback.get(record["id"])
        if verdict in ("wrong", "stale"):
            view["local_feedback"] = verdict
        return view

    records = [delivery(r) for r in records]
    wider_views = {key: ([delivery(r) for r in record] if isinstance(record, (list, tuple))
                         else delivery(record)) for key, record in wider.items()}
    extension_views = {key: [delivery(r) for r in choices] for key, choices in extensions.items()}
    extra = {k: v for k, v in context.items() if k not in
             {"records", "citations", "used_chars", "budget_chars", "omitted_count", "truncated", "abstained", "stale_count"}}
    ctx_share = getattr(context, "share", "top")
    if ctx_share not in CONTEXT_SHARE_MODES:
        ctx_share = "top"
    ctx_scores = getattr(context, "scores", None)
    if ctx_scores is not None and len(ctx_scores) != len(records):
        ctx_scores = None
    available = max(0, budget_chars - len(prefix))
    payload_budget = available
    while True:
        packed = pack_widened(records, wider_views, len(records), payload_budget, context.get("stale_count", 0),
                              extensions=extension_views, query=getattr(context, "query", None),
                              project=getattr(context, "project", None), share=ctx_share, scores=ctx_scores)
        packed["omitted_count"] += context.get("omitted_count", 0)
        packed["truncated"] = packed["truncated"] or bool(context.get("truncated"))
        packed.update(extra)
        text = json.dumps(packed, ensure_ascii=False)
        overflow = len(text) - available
        if overflow <= 0:
            tail = suffix if len(prefix) + len(text) + len(suffix) <= budget_chars else ""
            delivered = PackedContext(packed, records=[
                dict(full[r["id"]], **{k: r[k] for k in ("text", "text_truncated") if k in r})
                for r in packed["records"]])
            delivered.sources = tuple(full[s["id"]] for s in packed.sources)  # a re-render keeps identities
            delivered.wider = dict(wider)
            delivered.extensions = dict(extensions)
            delivered.query = getattr(context, "query", None)
            delivered.project = getattr(context, "project", None)
            delivered.share = packed.share
            delivered.scores = packed.scores
            delivered.evidence = {r['id']: getattr(context, 'evidence', {})[r['id']]
                                  for r in delivered['records'] if r['id'] in getattr(context, 'evidence', {})}
            return prefix + text + tail, delivered
        if payload_budget == 0:
            # A nonsensically small budget cannot carry even an empty envelope.
            return "", dict(packed, records=[], citations=[], abstained=True, used_chars=0)
        payload_budget = max(0, payload_budget - overflow - 8)

from vesper.blocks import _STRICT_PARTICLE_SURFACES


def _particle_stripped_tokens(query):
    """_tokens(query) without the particle surfaces (removed before stemming; punctuation is kept)."""
    return _tokens(re.sub(r"[a-z0-9]+", lambda m: " " if m.group() in _STRICT_PARTICLE_SURFACES else m.group(), _fold(query)))

