"""Opt-in, offline-first Mobile Inbox ingestion for Vesper (stdlib only).

Adapts non-blocking file locking and atomic settings persistence from
AvenoxBeyin v3.35.0 (`beyin_v3_devices.py`) and line-break sanitization /
slugify helpers from `beyin_v3_ingest_server.py`.

MIT License — Copyright (c) 2026 Avenox.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import time
import unicodedata

from vesper.frontmatter import utc_now_iso
from vesper.note_fs import _SURROGATE
from vesper.preferences import read as read_preferences
from vesper.secrets import OutsideSecretRefused

SCHEMA_VERSION = 1
DEFAULT_INTERVAL_SECONDS = 120
DEFAULT_SETTLE_SECONDS = 2.0
MAX_INBOX_FILE_BYTES = 512 * 1024  # 512 KiB
MAX_TITLE_CHARS = 200
MAX_DEVICE_CHARS = 64
MAX_TAGS = 20
MAX_TAG_CHARS = 40
TARGET_SUBDIR = "notes/personal"
DEFAULT_ICLOUD_INBOX = (
    Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/Vesper/Mobile Inbox"
)

STATE_SUBDIR = "mobile_inbox"
CONFIG_FILE = "config.json"
LOCK_FILE = "run.lock"
LEDGER_FILE = "ledger.sqlite3"
LAUNCHD_OUT_LOG = "launchd.out.log"
LAUNCHD_ERR_LOG = "launchd.err.log"

ALLOWED_KEYS = frozenset({
    "uuid",
    "id",
    "captured_at",
    "text",
    "title",
    "tags",
    "input_mode",
    "device",
    "schema",
})
ALLOWED_INPUT_MODES = frozenset({"text", "dictation"})
TEMP_SUFFIXES = (".tmp", ".part", ".crdownload", ".download")

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
    re.ASCII,
)
_LINE_BREAKS_RE = re.compile(r"[\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]+")
_TURKISH_ASCII = str.maketrans({
    "ç": "c", "Ç": "C",
    "ğ": "g", "Ğ": "G",
    "ı": "i", "İ": "I",
    "ö": "o", "Ö": "O",
    "ş": "s", "Ş": "S",
    "ü": "u", "Ü": "U",
    "â": "a", "Â": "A",
    "î": "i", "Î": "I",
    "û": "u", "Û": "U",
})


class MobileInboxError(ValueError):
    """Validation or configuration error for Mobile Inbox."""


class MobileInboxBusyError(OSError):
    """Another Mobile Inbox run already holds the machine-local lock."""


def _state_dir(state: Path) -> Path:
    return Path(state) / STATE_SUBDIR


def _config_path(state: Path) -> Path:
    return _state_dir(state) / CONFIG_FILE


def _ledger_path(state: Path) -> Path:
    return _state_dir(state) / LEDGER_FILE


def _lock_path(state: Path) -> Path:
    return _state_dir(state) / LOCK_FILE


def _atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    """Write a file atomically on the same filesystem with fsync (adapted from AvenoxBeyin)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _atomic_write_json(path: Path, payload: dict, *, mode: int = 0o600) -> None:
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, raw, mode=mode)


@contextmanager
def _run_lock(state: Path):
    """Non-blocking machine-local lock for single-shot Mobile Inbox runs."""
    lock_file = _lock_path(state)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with lock_file.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK, 13, 36):
                raise MobileInboxBusyError("another mobile-inbox run is in progress") from exc
            raise
        try:
            yield lock_file
        finally:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


def launchd_label(vault: Path) -> str:
    digest = hashlib.sha256(str(Path(vault).resolve()).encode("utf-8")).hexdigest()[:8]
    return f"com.vesper.mobile-inbox.{digest}"


def _launch_agents_path(launch_agents_dir: Path | None) -> Path:
    if launch_agents_dir is not None:
        return Path(launch_agents_dir).expanduser()
    return Path.home() / "Library" / "LaunchAgents"


def _plist_path(vault: Path, launch_agents_dir: Path | None = None) -> Path:
    return _launch_agents_path(launch_agents_dir) / f"{launchd_label(vault)}.plist"


def build_launchd_plist(
    vault: Path,
    state: Path,
    label: str,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    python_exe: str | None = None,
) -> bytes:
    vault_res = Path(vault).resolve()
    state_res = _state_dir(Path(state).resolve())
    exe = python_exe or sys.executable
    payload = {
        "Label": label,
        "ProgramArguments": [
            exe,
            "-B",
            str(vault_res / "vesper.py"),
            "mobile-inbox",
            "run",
            "--quiet",
        ],
        "WorkingDirectory": str(vault_res),
        "RunAtLoad": True,
        "StartInterval": int(interval_seconds),
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "StandardOutPath": str(state_res / LAUNCHD_OUT_LOG),
        "StandardErrorPath": str(state_res / LAUNCHD_ERR_LOG),
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=False)


def default_config() -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "enabled": False,
        "inbox_dir": str(DEFAULT_ICLOUD_INBOX),
        "interval_seconds": DEFAULT_INTERVAL_SECONDS,
        "settle_seconds": DEFAULT_SETTLE_SECONDS,
        "launchd_label": None,
        "launchd_plist": None,
    }


def read_config(state: Path) -> tuple[dict, bool]:
    """Read local config without creating any directory or file."""
    path = _config_path(state)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default_config(), True
    except (OSError, UnicodeError):
        return default_config(), False
    try:
        data = json.loads(raw)
    except ValueError:
        return default_config(), False
    if not isinstance(data, dict) or data.get("schema") != SCHEMA_VERSION:
        return default_config(), False
    merged = {**default_config(), **data}
    if not isinstance(merged.get("enabled"), bool):
        return default_config(), False
    if not isinstance(merged.get("inbox_dir"), str) or not merged["inbox_dir"].strip():
        return default_config(), False
    interval = merged.get("interval_seconds")
    if not isinstance(interval, int) or isinstance(interval, bool) or interval < 30:
        return default_config(), False
    settle = merged.get("settle_seconds")
    if not isinstance(settle, (int, float)) or isinstance(settle, bool) or settle < 0:
        return default_config(), False
    return merged, True


def _connect_ledger(state: Path, *, write: bool = True) -> sqlite3.Connection | None:
    path = _ledger_path(state)
    if not write and not path.is_file():
        return None
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    uri = f"file:{path}?mode=ro" if not write else str(path)
    db = sqlite3.connect(uri, uri=not write, timeout=10.0)
    db.row_factory = sqlite3.Row
    if write:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=5000")
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS inbox_files (
                filename TEXT PRIMARY KEY,
                file_size INTEGER NOT NULL,
                file_mtime_ns INTEGER NOT NULL,
                file_sha256 TEXT,
                uuid TEXT,
                payload_sha256 TEXT,
                status TEXT NOT NULL,
                reason TEXT,
                target_source TEXT,
                target_record_id TEXT,
                target_sha256 TEXT,
                captured_at TEXT,
                redacted_count INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                first_seen_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                imported_at TEXT
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS imported_uuids (
                uuid TEXT PRIMARY KEY,
                payload_sha256 TEXT NOT NULL,
                first_filename TEXT NOT NULL,
                target_source TEXT NOT NULL,
                target_record_id TEXT NOT NULL,
                target_sha256 TEXT,
                captured_at TEXT NOT NULL,
                imported_at TEXT,
                verified INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        db.commit()
    return db


def _meta_get(db: sqlite3.Connection | None, key: str, default: str | None = None) -> str | None:
    if db is None:
        return default
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row is not None else default


def _meta_set(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))


def _slugify(text: str, max_length: int = 40) -> str:
    transliterated = str(text or "").translate(_TURKISH_ASCII)
    normalized = unicodedata.normalize("NFKD", transliterated)
    cleaned = re.sub(r"[^\w\s-]", "", normalized).strip().lower()
    cleaned = re.sub(r"[-\s_]+", "-", cleaned)
    return cleaned[:max_length].strip("-") or "note"


def _clean_single_line(value: str) -> str:
    return _LINE_BREAKS_RE.sub(" ", str(value or "")).strip()


def _derive_title(text: str, explicit_title: str | None) -> str:
    if explicit_title is not None:
        cleaned = _clean_single_line(explicit_title)
        if cleaned:
            return cleaned[:MAX_TITLE_CHARS]
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line == "---":
            continue
        line = re.sub(r"^#{1,6}\s+", "", line).strip()
        if line:
            return _clean_single_line(line)[:80]
    return "Mobile Note"


def _parse_utc_timestamp(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MobileInboxError("invalid_captured_at")
    raw = value.strip()
    iso_candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(iso_candidate)
    except ValueError as exc:
        raise MobileInboxError("invalid_captured_at") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise MobileInboxError("naive_captured_at")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _no_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict:
    seen: set[str] = set()
    out: dict = {}
    for key, value in pairs:
        if key in seen:
            raise MobileInboxError("duplicate_json_key")
        seen.add(key)
        out[key] = value
    return out


def _read_inbox_file_bounded(path: Path) -> bytes:
    """Open regular non-symlink file with bounded read up to MAX_INBOX_FILE_BYTES."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise MobileInboxError("symlink_rejected") from None
        raise
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise MobileInboxError("non_regular_file")
        if info.st_size > MAX_INBOX_FILE_BYTES:
            raise MobileInboxError("file_too_large")
        chunks: list[bytes] = []
        total = 0
        while total <= MAX_INBOX_FILE_BYTES:
            chunk = handle.read(MAX_INBOX_FILE_BYTES + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_INBOX_FILE_BYTES:
            raise MobileInboxError("file_too_large")
        return b"".join(chunks)


def _validate_capture_bytes(raw: bytes) -> dict:
    if b"\x00" in raw:
        raise MobileInboxError("nul_byte_rejected")
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MobileInboxError("invalid_utf8") from exc
    if _SURROGATE.search(decoded):
        raise MobileInboxError("invalid_unicode_surrogate")
    try:
        data = json.loads(decoded, object_pairs_hook=_no_duplicate_json_keys)
    except MobileInboxError:
        raise
    except (ValueError, RecursionError) as exc:
        raise MobileInboxError("invalid_json") from exc
    if not isinstance(data, dict):
        raise MobileInboxError("json_root_not_object")
    unknown = set(data.keys()) - ALLOWED_KEYS
    if unknown:
        raise MobileInboxError("unknown_key")

    if "schema" in data and data["schema"] is not None:
        schema_val = data["schema"]
        if type(schema_val) is not int or schema_val != SCHEMA_VERSION:
            raise MobileInboxError("unsupported_schema")

    raw_uuid = data.get("uuid")
    raw_id = data.get("id")
    if raw_uuid is not None and raw_id is not None and raw_uuid != raw_id:
        raise MobileInboxError("conflicting_uuid_fields")
    uid_candidate = raw_uuid if raw_uuid is not None else raw_id
    if not isinstance(uid_candidate, str) or not _UUID_RE.fullmatch(uid_candidate.strip()):
        raise MobileInboxError("invalid_uuid")
    uid = uid_candidate.strip().lower()

    captured_at = _parse_utc_timestamp(data.get("captured_at"))

    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        raise MobileInboxError("empty_text")
    if "\x00" in text or _SURROGATE.search(text):
        raise MobileInboxError("invalid_text")

    title = data.get("title")
    if title is not None:
        if not isinstance(title, str) or len(title) > MAX_TITLE_CHARS or "\x00" in title or _SURROGATE.search(title):
            raise MobileInboxError("invalid_title")

    tags_raw = data.get("tags")
    tags: list[str] = []
    if tags_raw is not None:
        if not isinstance(tags_raw, list) or len(tags_raw) > MAX_TAGS:
            raise MobileInboxError("invalid_tags")
        for item in tags_raw:
            if (
                not isinstance(item, str)
                or not item.strip()
                or len(item) > MAX_TAG_CHARS
                or "\x00" in item
                or _SURROGATE.search(item)
            ):
                raise MobileInboxError("invalid_tags")
            clean_tag = _slugify(item, max_length=MAX_TAG_CHARS)
            if clean_tag and clean_tag not in tags:
                tags.append(clean_tag)

    input_mode = data.get("input_mode")
    if input_mode is not None:
        if not isinstance(input_mode, str) or input_mode not in ALLOWED_INPUT_MODES:
            raise MobileInboxError("invalid_input_mode")

    device = data.get("device")
    if device is not None:
        if not isinstance(device, str) or len(device) > MAX_DEVICE_CHARS or "\x00" in device or _SURROGATE.search(device):
            raise MobileInboxError("invalid_device")
        device = _clean_single_line(device) or None

    canonical = {
        "uuid": uid,
        "captured_at": captured_at,
        "text": text,
        "title": title,
        "tags": tags,
        "input_mode": input_mode,
        "device": device,
    }
    try:
        canonical_bytes = json.dumps(
            canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise MobileInboxError("invalid_unicode_surrogate") from exc
    payload_sha256 = hashlib.sha256(canonical_bytes).hexdigest()
    canonical["payload_sha256"] = payload_sha256
    return canonical


def _scan_inbox_dir(inbox_dir: Path) -> tuple[bool, list[tuple[str, int, int, bool]], int, str]:
    """Scan inbox_dir cheaply.

    Returns (exists, entries[(name, size, mtime_ns, is_symlink)], syncing_placeholders, dir_signature).
    """
    if not inbox_dir.is_dir():
        return False, [], 0, "missing"
    entries: list[tuple[str, int, int, bool]] = []
    placeholders = 0
    try:
        with os.scandir(inbox_dir) as it:
            for entry in it:
                name = entry.name
                if name.endswith(".icloud"):
                    placeholders += 1
                    continue
                if name.startswith("."):
                    continue
                lower = name.lower()
                if lower.endswith(TEMP_SUFFIXES) or not lower.endswith(".json"):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                is_link = stat.S_ISLNK(st.st_mode)
                entries.append((name, int(st.st_size), int(st.st_mtime_ns), is_link))
    except OSError:
        return False, [], 0, "unreadable"
    entries.sort(key=lambda item: item[0])
    hasher = hashlib.sha256()
    hasher.update(f"placeholders:{placeholders}\n".encode("utf-8"))
    for name, size, mtime_ns, is_link in entries:
        hasher.update(f"{name}\0{size}\0{mtime_ns}\0{int(is_link)}\n".encode("utf-8"))
    return True, entries, placeholders, hasher.hexdigest()


def _target_source_path(capture: dict) -> str:
    dt = datetime.strptime(capture["captured_at"], "%Y-%m-%dT%H:%M:%SZ")
    stamp = dt.strftime("%Y%m%d-%H%M%S")
    return f"{TARGET_SUBDIR}/{stamp}-{capture['uuid']}.md"


def _build_note_args(capture: dict) -> tuple[str, str, dict]:
    source = _target_source_path(capture)
    title = _derive_title(capture["text"], capture.get("title"))
    tags = ["mobile-inbox", "personal"]
    for t in capture.get("tags") or ():
        if t not in tags:
            tags.append(t)
    metadata: dict = {
        "id": f"mobile-{capture['uuid']}",
        "title": title,
        "kind": "note",
        "visibility": "internal",
        "remote_allowed": False,
        "source_channel": "mobile-inbox",
        "mobile_uuid": capture["uuid"],
        "captured_at": capture["captured_at"],
        "tags": tags,
    }
    if capture.get("input_mode"):
        metadata["input_mode"] = capture["input_mode"]
    if capture.get("device"):
        metadata["device"] = capture["device"]
    body = capture["text"]
    if body.lstrip().startswith("---"):
        body = f"# {title}\n\n{body}"
    return source, body, metadata


def _ledger_counts(db: sqlite3.Connection | None, syncing_placeholders: int = 0) -> dict:
    counts = {
        "submitted": 0,
        "imported": 0,
        "pending": 0,
        "duplicate": 0,
        "rejected": 0,
    }
    if db is None:
        counts["pending"] = syncing_placeholders
        return counts
    rows = db.execute("SELECT status, COUNT(*) FROM inbox_files GROUP BY status").fetchall()
    for status, num in rows:
        counts["submitted"] += int(num)
        if status in ("imported", "pending", "duplicate", "rejected"):
            counts[status] += int(num)
    if syncing_placeholders:
        counts["pending"] += int(syncing_placeholders)
    return counts


def _upsert_file_row(
    db: sqlite3.Connection,
    *,
    filename: str,
    file_size: int,
    file_mtime_ns: int,
    file_sha256: str | None,
    uid: str | None,
    payload_sha256: str | None,
    status: str,
    reason: str | None,
    target_source: str | None = None,
    target_record_id: str | None = None,
    target_sha256: str | None = None,
    captured_at: str | None = None,
    redacted_count: int = 0,
    now_iso: str,
    imported_at: str | None = None,
) -> None:
    existing = db.execute(
        "SELECT attempts, first_seen_at FROM inbox_files WHERE filename = ?",
        (filename,),
    ).fetchone()
    attempts = int(existing[0]) + 1 if existing else 1
    first_seen = existing[1] if existing else now_iso
    db.execute(
        """
        INSERT INTO inbox_files (
            filename, file_size, file_mtime_ns, file_sha256, uuid, payload_sha256,
            status, reason, target_source, target_record_id, target_sha256,
            captured_at, redacted_count, attempts, first_seen_at, updated_at, imported_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(filename) DO UPDATE SET
            file_size = excluded.file_size,
            file_mtime_ns = excluded.file_mtime_ns,
            file_sha256 = excluded.file_sha256,
            uuid = COALESCE(excluded.uuid, inbox_files.uuid),
            payload_sha256 = COALESCE(excluded.payload_sha256, inbox_files.payload_sha256),
            status = excluded.status,
            reason = excluded.reason,
            target_source = COALESCE(excluded.target_source, inbox_files.target_source),
            target_record_id = COALESCE(excluded.target_record_id, inbox_files.target_record_id),
            target_sha256 = COALESCE(excluded.target_sha256, inbox_files.target_sha256),
            captured_at = COALESCE(excluded.captured_at, inbox_files.captured_at),
            redacted_count = excluded.redacted_count,
            attempts = excluded.attempts,
            updated_at = excluded.updated_at,
            imported_at = COALESCE(excluded.imported_at, inbox_files.imported_at)
        """,
        (
            filename,
            file_size,
            file_mtime_ns,
            file_sha256,
            uid,
            payload_sha256,
            status,
            reason,
            target_source,
            target_record_id,
            target_sha256,
            captured_at,
            redacted_count,
            attempts,
            first_seen,
            now_iso,
            imported_at,
        ),
    )


def _launchd_status(vault: Path, cfg: dict, launch_agents_dir: Path | None = None) -> dict:
    label = cfg.get("launchd_label") or launchd_label(vault)
    plist_str = cfg.get("launchd_plist")
    plist_file = Path(plist_str) if plist_str else _plist_path(vault, launch_agents_dir)
    installed = plist_file.is_file()
    loaded = False
    if installed and sys.platform == "darwin" and launch_agents_dir is None:
        try:
            uid = os.getuid()
            proc = subprocess.run(
                ["launchctl", "print", f"gui/{uid}/{label}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=False,
            )
            loaded = proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            loaded = False
    return {
        "label": label,
        "plist_path": str(plist_file),
        "installed": installed,
        "loaded": loaded,
    }


def _launchctl_load(plist_file: Path, label: str) -> tuple[bool, str | None]:
    if sys.platform != "darwin":
        return False, "launchd_unsupported_platform"
    uid = os.getuid()
    domain = f"gui/{uid}"
    try:
        subprocess.run(
            ["launchctl", "bootout", domain, str(plist_file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        proc = subprocess.run(
            ["launchctl", "bootstrap", domain, str(plist_file)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            return True, None
        return False, (proc.stderr or proc.stdout or "launchctl_bootstrap_failed").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, type(exc).__name__


def _launchctl_unload(plist_file: Path, label: str | None = None) -> None:
    if sys.platform != "darwin":
        return
    uid = os.getuid()
    if plist_file.exists():
        try:
            subprocess.run(
                ["launchctl", "bootout", f"gui/{uid}", str(plist_file)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    if label:
        try:
            subprocess.run(
                ["launchctl", "bootout", f"gui/{uid}/{label}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass


def enable_inbox(
    vault: Path,
    state: Path,
    *,
    inbox_dir: str | Path | None = None,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    install_launchd: bool = True,
    launch_agents_dir: str | Path | None = None,
) -> dict:
    vault = Path(vault).resolve()
    state = Path(state).resolve()
    if interval_seconds < 30:
        raise MobileInboxError("interval_seconds must be at least 30")
    if settle_seconds < 0:
        raise MobileInboxError("settle_seconds must be non-negative")
    target_inbox = Path(inbox_dir).expanduser() if inbox_dir else DEFAULT_ICLOUD_INBOX
    label = launchd_label(vault)
    agents_dir = Path(launch_agents_dir).expanduser() if launch_agents_dir else None
    plist_file = _plist_path(vault, agents_dir)

    should_write_plist = sys.platform == "darwin" or agents_dir is not None
    loaded = False
    launchd_error = None
    if should_write_plist:
        plist_bytes = build_launchd_plist(vault, state, label, interval_seconds=interval_seconds)
        _atomic_write_bytes(plist_file, plist_bytes, mode=0o644)
        if install_launchd and agents_dir is None:
            loaded, launchd_error = _launchctl_load(plist_file, label)

    cfg = {
        "schema": SCHEMA_VERSION,
        "enabled": True,
        "inbox_dir": str(target_inbox),
        "interval_seconds": int(interval_seconds),
        "settle_seconds": float(settle_seconds),
        "launchd_label": label if should_write_plist else None,
        "launchd_plist": str(plist_file) if should_write_plist else None,
    }
    _atomic_write_json(_config_path(state), cfg)
    result = {
        "status": "enabled",
        "enabled": True,
        "inbox_dir": str(target_inbox),
        "interval_seconds": int(interval_seconds),
        "settle_seconds": float(settle_seconds),
        "launchd": {
            "label": label,
            "plist_path": str(plist_file) if should_write_plist else None,
            "installed": plist_file.is_file() if should_write_plist else False,
            "loaded": loaded,
        },
    }
    if launchd_error:
        result["launchd"]["error"] = launchd_error
    return result


def disable_inbox(
    vault: Path,
    state: Path,
    *,
    unload_launchd: bool = True,
    launch_agents_dir: str | Path | None = None,
) -> dict:
    vault = Path(vault).resolve()
    state = Path(state).resolve()
    cfg, _valid = read_config(state)
    label = cfg.get("launchd_label") or launchd_label(vault)
    agents_dir = Path(launch_agents_dir).expanduser() if launch_agents_dir else None
    default_plist = _plist_path(vault, agents_dir)
    if (
        agents_dir is None
        and cfg.get("launchd_plist")
        and isinstance(label, str)
        and label.startswith("com.vesper.mobile-inbox.")
        and Path(cfg["launchd_plist"]).name == f"{label}.plist"
    ):
        plist_file = Path(cfg["launchd_plist"])
    else:
        plist_file = default_plist

    if unload_launchd and agents_dir is None and (plist_file.exists() or cfg.get("enabled")):
        _launchctl_unload(plist_file, label)
    if (plist_file.is_file() or plist_file.is_symlink()) and (
        isinstance(label, str)
        and label.startswith("com.vesper.mobile-inbox.")
        and plist_file.name == f"{label}.plist"
    ):
        try:
            plist_file.unlink()
        except OSError:
            pass

    if _config_path(state).exists():
        updated = {**cfg, "enabled": False, "launchd_loaded": False}
        updated.pop("launchd_loaded", None)
        _atomic_write_json(_config_path(state), updated)

    return {
        "status": "disabled",
        "enabled": False,
        "inbox_dir": cfg["inbox_dir"],
        "launchd": {
            "label": label,
            "plist_path": str(plist_file),
            "installed": plist_file.is_file(),
            "loaded": False,
        },
    }


def disable_on_uninstall(vault: Path, state: Path) -> dict | None:
    """Safely disable Mobile Inbox and unload its launchd job during uninstall.

    Returns None without creating files or invoking launchctl when Mobile Inbox
    was never configured for this vault/state.
    """
    vault = Path(vault).resolve()
    state = Path(state).resolve()
    if not _config_path(state).exists() and not _plist_path(vault).exists():
        return None
    return disable_inbox(vault, state, unload_launchd=True)


def inbox_status(
    vault: Path,
    state: Path,
    *,
    launch_agents_dir: str | Path | None = None,
) -> dict:
    vault = Path(vault).resolve()
    state = Path(state).resolve()
    cfg, cfg_valid = read_config(state)
    inbox_dir = Path(cfg["inbox_dir"])
    exists, _entries, placeholders, _sig = _scan_inbox_dir(inbox_dir) if cfg["enabled"] else (inbox_dir.is_dir(), [], 0, "")
    db = _connect_ledger(state, write=False)
    try:
        counts = _ledger_counts(db, syncing_placeholders=placeholders)
        last_run_at = _meta_get(db, "last_run_at")
        last_run_status = _meta_get(db, "last_run_status")
        last_summary_raw = _meta_get(db, "last_run_summary")
        last_summary = json.loads(last_summary_raw) if last_summary_raw else None
    except (sqlite3.Error, ValueError):
        counts = _ledger_counts(None, syncing_placeholders=placeholders)
        last_run_at = last_run_status = last_summary = None
    finally:
        if db is not None:
            db.close()

    agents_dir = Path(launch_agents_dir).expanduser() if launch_agents_dir else None
    return {
        "status": "enabled" if cfg["enabled"] else "disabled",
        "enabled": cfg["enabled"],
        "config_valid": cfg_valid,
        "inbox_dir": str(inbox_dir),
        "inbox_exists": exists,
        "interval_seconds": cfg["interval_seconds"],
        "settle_seconds": cfg["settle_seconds"],
        "syncing_placeholders": placeholders,
        "counts": counts,
        "last_run_at": last_run_at,
        "last_run_status": last_run_status,
        "last_run_summary": last_summary,
        "launchd": _launchd_status(vault, cfg, agents_dir),
    }


def _default_make_sync(vault: Path, state: Path):
    from vesper.sync import SyncEngine
    return SyncEngine(vault, state)


def _recover_unverified(
    db: sqlite3.Connection,
    vault: Path,
    engine,
    now_iso: str,
) -> tuple[list[dict], int]:
    """Recover any imported_uuids rows left at verified=0 by a prior crash."""
    rows = db.execute(
        """
        SELECT uuid, first_filename, target_source, target_record_id, target_sha256
        FROM imported_uuids WHERE verified = 0
        """
    ).fetchall()
    if not rows:
        return [], 0
    staged_for_verify: list[dict] = []
    for row in rows:
        uid = row["uuid"]
        source = row["target_source"]
        record_id = row["target_record_id"]
        expected_sha = row["target_sha256"]
        path = vault / source
        if path.is_file():
            try:
                disk_sha = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
            staged_for_verify.append({
                "uuid": uid,
                "filename": row["first_filename"],
                "source": source,
                "record_id": record_id,
                "sha256": expected_sha or disk_sha,
                "_is_recovery": True,
            })
    return staged_for_verify, len(rows)


def run_inbox(
    vault: Path,
    state: Path,
    *,
    force: bool = False,
    retry_rejected: bool = False,
    make_sync=None,
) -> dict:
    vault = Path(vault).resolve()
    state = Path(state).resolve()
    cfg, cfg_valid = read_config(state)
    if not cfg_valid:
        return {
            "status": "error",
            "enabled": False,
            "error": "invalid_config",
            "message": "mobile_inbox config.json is invalid",
        }
    if not cfg["enabled"]:
        return {
            "status": "disabled",
            "enabled": False,
            "inbox_dir": cfg["inbox_dir"],
            "syncing_placeholders": 0,
            "counts": _ledger_counts(None),
        }

    try:
        with _run_lock(state):
            return _run_inbox_locked(
                vault,
                state,
                cfg,
                force=force,
                retry_rejected=retry_rejected,
                make_sync=make_sync,
            )
    except MobileInboxBusyError:
        return {
            "status": "busy",
            "enabled": True,
            "inbox_dir": cfg["inbox_dir"],
            "message": "another mobile-inbox run is in progress",
        }


def _run_inbox_locked(
    vault: Path,
    state: Path,
    cfg: dict,
    *,
    force: bool,
    retry_rejected: bool,
    make_sync,
) -> dict:
    now_wall = time.time()
    now_iso = utc_now_iso()
    inbox_dir = Path(cfg["inbox_dir"])
    settle_ns = int(float(cfg["settle_seconds"]) * 1_000_000_000)

    exists, entries, placeholders, dir_sig = _scan_inbox_dir(inbox_dir)

    db = _connect_ledger(state, write=True)
    try:
        saved_sig = _meta_get(db, "dir_signature")
        pending_db = db.execute("SELECT COUNT(*) FROM inbox_files WHERE status = 'pending'").fetchone()[0]
        unverified_db = db.execute("SELECT COUNT(*) FROM imported_uuids WHERE verified = 0").fetchone()[0]

        if not exists and not unverified_db and not pending_db:
            _meta_set(db, "dir_signature", dir_sig)
            _meta_set(db, "last_run_at", now_iso)
            _meta_set(db, "last_run_status", "empty")
            db.commit()
            return {
                "status": "empty",
                "enabled": True,
                "inbox_dir": str(inbox_dir),
                "inbox_exists": False,
                "syncing_placeholders": placeholders,
                "counts": _ledger_counts(db, syncing_placeholders=placeholders),
            }

        if exists and not entries and not placeholders and not unverified_db and not pending_db:
            _meta_set(db, "dir_signature", dir_sig)
            _meta_set(db, "last_run_at", now_iso)
            _meta_set(db, "last_run_status", "empty")
            db.commit()
            return {
                "status": "empty",
                "enabled": True,
                "inbox_dir": str(inbox_dir),
                "inbox_exists": True,
                "syncing_placeholders": 0,
                "counts": _ledger_counts(db, syncing_placeholders=0),
            }

        if (
            not force
            and not retry_rejected
            and saved_sig == dir_sig
            and pending_db == 0
            and unverified_db == 0
        ):
            _meta_set(db, "last_run_at", now_iso)
            _meta_set(db, "last_run_status", "unchanged")
            db.commit()
            return {
                "status": "unchanged",
                "enabled": True,
                "inbox_dir": str(inbox_dir),
                "inbox_exists": exists,
                "syncing_placeholders": placeholders,
                "counts": _ledger_counts(db, syncing_placeholders=placeholders),
            }

        # Load existing file signatures from ledger to skip unchanged processed files.
        existing_rows = {
            row["filename"]: row
            for row in db.execute(
                "SELECT filename, file_size, file_mtime_ns, status, reason FROM inbox_files"
            ).fetchall()
        }

        to_process: list[tuple[str, int, int, bool]] = []
        now_ns = int(now_wall * 1_000_000_000)
        for name, size, mtime_ns, is_link in entries:
            prev = existing_rows.get(name)
            if prev is not None:
                same_sig = int(prev["file_size"]) == size and int(prev["file_mtime_ns"]) == mtime_ns
                prev_status = prev["status"]
                if prev_status in ("imported", "duplicate") and same_sig and not force:
                    continue
                if prev_status == "rejected" and same_sig and not (force or (retry_rejected and prev["reason"] == "secret_rejected")):
                    continue
            if not is_link and settle_ns > 0 and (now_ns - mtime_ns) < settle_ns:
                _upsert_file_row(
                    db,
                    filename=name,
                    file_size=size,
                    file_mtime_ns=mtime_ns,
                    file_sha256=None,
                    uid=None,
                    payload_sha256=None,
                    status="pending",
                    reason="settling",
                    now_iso=now_iso,
                )
                continue
            to_process.append((name, size, mtime_ns, is_link))

        run_imported = 0
        run_duplicate = 0
        run_rejected = 0
        run_pending = 0
        engine = None
        orig_secret_policy = None
        staged_items: list[dict] = []

        def _get_engine():
            nonlocal engine, orig_secret_policy
            if engine is None:
                factory = make_sync or (lambda: _default_make_sync(vault, state))
                engine = factory()
                orig_secret_policy = engine.secret_policy
                prefs = read_preferences(vault)
                engine.secret_policy = "mask" if prefs.get("secret_filter") else "refuse"
                engine.sync()
            return engine

        try:
            # First recover any previously unverified rows.
            if unverified_db:
                recovery_items, _ = _recover_unverified(db, vault, _get_engine(), now_iso)
                staged_items.extend(recovery_items)

            # Preload known UUIDs for fast duplicate/conflict checks.
            known_uuids = {
                row["uuid"]: (
                    row["payload_sha256"],
                    row["first_filename"],
                    row["target_source"],
                    row["target_record_id"],
                    row["verified"],
                )
                for row in db.execute(
                    "SELECT uuid, payload_sha256, first_filename, target_source, target_record_id, verified FROM imported_uuids"
                ).fetchall()
            }
            pending_duplicates: dict[str, list[str]] = {}

            for name, size, mtime_ns, is_link in to_process:
                file_path = inbox_dir / name
                if is_link:
                    _upsert_file_row(
                        db,
                        filename=name,
                        file_size=size,
                        file_mtime_ns=mtime_ns,
                        file_sha256=None,
                        uid=None,
                        payload_sha256=None,
                        status="rejected",
                        reason="symlink_rejected",
                        now_iso=now_iso,
                    )
                    run_rejected += 1
                    continue

                if size > MAX_INBOX_FILE_BYTES:
                    _upsert_file_row(
                        db,
                        filename=name,
                        file_size=size,
                        file_mtime_ns=mtime_ns,
                        file_sha256=None,
                        uid=None,
                        payload_sha256=None,
                        status="rejected",
                        reason="file_too_large",
                        now_iso=now_iso,
                    )
                    run_rejected += 1
                    continue

                try:
                    raw = _read_inbox_file_bounded(file_path)
                except MobileInboxError as exc:
                    _upsert_file_row(
                        db,
                        filename=name,
                        file_size=size,
                        file_mtime_ns=mtime_ns,
                        file_sha256=None,
                        uid=None,
                        payload_sha256=None,
                        status="rejected",
                        reason=str(exc),
                        now_iso=now_iso,
                    )
                    run_rejected += 1
                    continue
                except OSError:
                    _upsert_file_row(
                        db,
                        filename=name,
                        file_size=size,
                        file_mtime_ns=mtime_ns,
                        file_sha256=None,
                        uid=None,
                        payload_sha256=None,
                        status="pending",
                        reason="read_error",
                        now_iso=now_iso,
                    )
                    run_pending += 1
                    continue

                file_sha = hashlib.sha256(raw).hexdigest()
                try:
                    capture = _validate_capture_bytes(raw)
                except MobileInboxError as exc:
                    _upsert_file_row(
                        db,
                        filename=name,
                        file_size=size,
                        file_mtime_ns=mtime_ns,
                        file_sha256=file_sha,
                        uid=None,
                        payload_sha256=None,
                        status="rejected",
                        reason=str(exc),
                        now_iso=now_iso,
                    )
                    run_rejected += 1
                    continue

                uid = capture["uuid"]
                payload_sha = capture["payload_sha256"]
                known = known_uuids.get(uid)
                if known is not None:
                    known_payload_sha, known_first_filename, known_source, known_record_id, known_verified = known
                    if known_payload_sha != payload_sha:
                        _upsert_file_row(
                            db,
                            filename=name,
                            file_size=size,
                            file_mtime_ns=mtime_ns,
                            file_sha256=file_sha,
                            uid=uid,
                            payload_sha256=payload_sha,
                            status="rejected",
                            reason="uuid_conflict",
                            captured_at=capture["captured_at"],
                            now_iso=now_iso,
                        )
                        run_rejected += 1
                        continue
                    if known_verified:
                        if name == known_first_filename:
                            continue
                        _upsert_file_row(
                            db,
                            filename=name,
                            file_size=size,
                            file_mtime_ns=mtime_ns,
                            file_sha256=file_sha,
                            uid=uid,
                            payload_sha256=payload_sha,
                            status="duplicate",
                            reason="duplicate_uuid",
                            target_source=known_source,
                            target_record_id=known_record_id,
                            captured_at=capture["captured_at"],
                            now_iso=now_iso,
                        )
                        run_duplicate += 1
                        continue
                    # Already recorded as unverified -> recovery handles verification if file exists.
                    if (vault / known_source).is_file():
                        if name == known_first_filename:
                            continue
                        _upsert_file_row(
                            db,
                            filename=name,
                            file_size=size,
                            file_mtime_ns=mtime_ns,
                            file_sha256=file_sha,
                            uid=uid,
                            payload_sha256=payload_sha,
                            status="pending",
                            reason="awaiting_index_verification",
                            target_source=known_source,
                            target_record_id=known_record_id,
                            captured_at=capture["captured_at"],
                            now_iso=now_iso,
                        )
                        pending_duplicates.setdefault(uid, []).append(name)
                        continue

                source, body, metadata = _build_note_args(capture)
                eng = _get_engine()
                try:
                    staged = eng.note_create(
                        source,
                        body,
                        metadata,
                        idempotency_key=f"mobile-inbox-{uid}",
                        _defer_sync=True,
                    )
                except OutsideSecretRefused:
                    _upsert_file_row(
                        db,
                        filename=name,
                        file_size=size,
                        file_mtime_ns=mtime_ns,
                        file_sha256=file_sha,
                        uid=uid,
                        payload_sha256=payload_sha,
                        status="rejected",
                        reason="secret_rejected",
                        captured_at=capture["captured_at"],
                        now_iso=now_iso,
                    )
                    run_rejected += 1
                    continue
                except Exception as exc:
                    _upsert_file_row(
                        db,
                        filename=name,
                        file_size=size,
                        file_mtime_ns=mtime_ns,
                        file_sha256=file_sha,
                        uid=uid,
                        payload_sha256=payload_sha,
                        status="pending",
                        reason=f"write_error:{type(exc).__name__}",
                        captured_at=capture["captured_at"],
                        now_iso=now_iso,
                    )
                    run_pending += 1
                    continue

                record_id = staged.get("record_id") or metadata["id"]
                target_sha = staged["sha256"]
                redacted = int(staged.get("redacted") or 0)
                db.execute(
                    """
                    INSERT OR REPLACE INTO imported_uuids (
                        uuid, payload_sha256, first_filename, target_source, target_record_id,
                        target_sha256, captured_at, imported_at, verified
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (uid, payload_sha, name, source, record_id, target_sha, capture["captured_at"], None),
                )
                _upsert_file_row(
                    db,
                    filename=name,
                    file_size=size,
                    file_mtime_ns=mtime_ns,
                    file_sha256=file_sha,
                    uid=uid,
                    payload_sha256=payload_sha,
                    status="pending",
                    reason="awaiting_index_verification",
                    target_source=source,
                    target_record_id=record_id,
                    target_sha256=target_sha,
                    captured_at=capture["captured_at"],
                    redacted_count=redacted,
                    now_iso=now_iso,
                )
                known_uuids[uid] = (payload_sha, name, source, record_id, 0)
                staged["uuid"] = uid
                staged["filename"] = name
                staged["file_size"] = size
                staged["file_mtime_ns"] = mtime_ns
                staged["file_sha256"] = file_sha
                staged["payload_sha256"] = payload_sha
                staged["captured_at"] = capture["captured_at"]
                staged["redacted_count"] = redacted
                staged_items.append(staged)
            db.commit()

            if staged_items:
                eng = _get_engine()
                try:
                    verified_map, failed_map, _sync_res = eng.verify_indexed_notes(staged_items)
                except Exception as exc:
                    err_reason = f"verify_error:{type(exc).__name__}"
                    for item in staged_items:
                        uid = item["uuid"]
                        fname = item["filename"]
                        db.execute(
                            """
                            UPDATE inbox_files
                            SET status = 'pending', reason = ?, updated_at = ?
                            WHERE filename = ? AND uuid = ? AND status = 'pending'
                            """,
                            (err_reason, now_iso, fname, uid),
                        )
                        run_pending += 1
                        for dup_name in pending_duplicates.pop(uid, []):
                            db.execute(
                                """
                                UPDATE inbox_files
                                SET status = 'pending', reason = ?, updated_at = ?
                                WHERE filename = ? AND uuid = ? AND status = 'pending'
                                """,
                                (err_reason, now_iso, dup_name, uid),
                            )
                            run_pending += 1
                    db.commit()
                else:
                    for item in staged_items:
                        source = item["source"]
                        uid = item["uuid"]
                        fname = item["filename"]
                        if source in verified_map:
                            db.execute(
                                "UPDATE imported_uuids SET verified = 1, imported_at = ? WHERE uuid = ?",
                                (now_iso, uid),
                            )
                            db.execute(
                                """
                                UPDATE inbox_files
                                SET status = 'imported', reason = NULL, imported_at = ?, updated_at = ?
                                WHERE filename = ? AND uuid = ? AND status = 'pending'
                                """,
                                (now_iso, now_iso, fname, uid),
                            )
                            run_imported += 1
                            for dup_name in pending_duplicates.pop(uid, []):
                                db.execute(
                                    """
                                    UPDATE inbox_files
                                    SET status = 'duplicate', reason = 'duplicate_uuid', updated_at = ?
                                    WHERE filename = ? AND uuid = ? AND status = 'pending'
                                    """,
                                    (now_iso, dup_name, uid),
                                )
                                run_duplicate += 1
                        else:
                            reason = failed_map.get(source, "index_verification_failed")
                            db.execute(
                                """
                                UPDATE inbox_files
                                SET status = 'pending', reason = ?, updated_at = ?
                                WHERE filename = ? AND uuid = ? AND status = 'pending'
                                """,
                                (reason, now_iso, fname, uid),
                            )
                            run_pending += 1
                            for dup_name in pending_duplicates.pop(uid, []):
                                db.execute(
                                    """
                                    UPDATE inbox_files
                                    SET status = 'pending', reason = ?, updated_at = ?
                                    WHERE filename = ? AND uuid = ? AND status = 'pending'
                                    """,
                                    (reason, now_iso, dup_name, uid),
                                )
                                run_pending += 1
                    db.commit()
            for dups in pending_duplicates.values():
                run_pending += len(dups)
        finally:
            if engine is not None:
                engine.secret_policy = orig_secret_policy

        counts = _ledger_counts(db, syncing_placeholders=placeholders)
        overall_status = "succeeded"
        if run_pending > 0 and run_imported == 0 and run_duplicate == 0 and run_rejected == 0:
            overall_status = "pending"
        elif run_pending > 0 or run_rejected > 0:
            overall_status = "partial"
        if not exists and unverified_db == 0:
            overall_status = "empty"

        summary = {
            "imported_this_run": run_imported,
            "duplicate_this_run": run_duplicate,
            "rejected_this_run": run_rejected,
            "pending_this_run": run_pending,
        }
        _meta_set(db, "dir_signature", dir_sig)
        _meta_set(db, "last_run_at", now_iso)
        _meta_set(db, "last_run_status", overall_status)
        _meta_set(db, "last_run_summary", json.dumps(summary))
        db.commit()
        return {
            "status": overall_status,
            "enabled": True,
            "inbox_dir": str(inbox_dir),
            "inbox_exists": exists,
            "syncing_placeholders": placeholders,
            "counts": counts,
            "run": summary,
        }
    finally:
        db.close()


def retry_inbox(
    vault: Path,
    state: Path,
    *,
    make_sync=None,
) -> dict:
    return run_inbox(vault, state, force=True, retry_rejected=True, make_sync=make_sync)
