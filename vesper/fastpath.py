"""Zero-heavy-import performance primitives: state pycache, fast SQLite URI, vault dirty signature, stat cache."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

_URI_SAFE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
_SKIP_DIRS = frozenset({
    ".git", ".obsidian", ".claude", ".codex", ".agents", ".kiro", ".opencode",
    ".omp", ".pi", ".vesper-note-write", "__pycache__", "node_modules", ".venv",
})
_CONFIG_FILES = (
    ".vesper-preferences.json",
    ".vesper-projects.json",
    ".vesper-workspaces.json",
    ".vesper-parts.json",
    ".vesper-note-language.json",
    ".vesper-exclusions.json",
    ".vesper-remote.json",
)
_STATE_CONFIG_FILES = (
    "index.json",
    "index-root.json",
)
VAULT_SIG_FILE = "vault-sig.json"
STAT_CACHE_FILE = "stat-cache.json"


def enable_state_pycache(state: Path | str, vault: Path | str | None = None) -> bool:
    """Redirect Python .pyc writes into <state>/pycache so the vault stays 100% clean."""
    try:
        state_path = Path(state).expanduser().resolve()
        if vault is not None:
            vault_path = Path(vault).expanduser().resolve()
            if state_path == vault_path or vault_path in state_path.parents:
                return False
        if state_path.is_symlink() or not state_path.is_dir():
            return False
        cache_dir = state_path / "pycache"
        if cache_dir.is_symlink():
            return False
        cache_dir.mkdir(exist_ok=True)
        if not os.access(cache_dir, os.W_OK | os.X_OK):
            return False
        sys.pycache_prefix = str(cache_dir)
        sys.dont_write_bytecode = False
        return True
    except OSError:
        return False


def sqlite_file_uri(path: Path | str, query: str = "") -> str:
    """Build a SQLite file: URI without importing urllib.request / http.client / ssl."""
    resolved = Path(path).resolve()
    raw = resolved.as_posix()
    if not raw.startswith("/"):
        raw = "/" + raw
    encoded = "".join(chr(b) if b in _URI_SAFE else f"%{b:02X}" for b in raw.encode("utf-8"))
    if len(encoded) >= 5 and encoded[0] == "/" and encoded[2:5] == "%3A":
        encoded = "/" + encoded[1] + ":" + encoded[5:]
    return f"file://{encoded}" + (f"?{query}" if query else "")


def _mix64(data: bytes) -> int:
    return int.from_bytes(hashlib.blake2b(data, digest_size=8).digest(), "little")


def vault_signature(vault: Path | str, state: Path | str | None = None) -> dict:
    """Fast (~0.5-1 ms) directory signature of Markdown files and vault settings via os.scandir."""
    root = os.fspath(Path(vault).resolve())
    md_count = 0
    md_size = 0
    md_xor = 0
    md_sum = 0
    dir_count = 0
    dir_xor = 0
    stack = [("", root)]
    while stack:
        rel_dir, cur_dir = stack.pop()
        try:
            st_dir = os.lstat(cur_dir)
        except OSError:
            continue
        if stat.S_ISLNK(st_dir.st_mode):
            continue
        dir_count += 1
        dir_xor ^= _mix64(f"D:{rel_dir}:{st_dir.st_mtime_ns}".encode("utf-8", "surrogateescape"))
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    name = entry.name
                    if entry.is_dir(follow_symlinks=False):
                        if name in _SKIP_DIRS or name.startswith("."):
                            continue
                        child_rel = f"{rel_dir}/{name}" if rel_dir else name
                        stack.append((child_rel, entry.path))
                    elif name.endswith(".md"):
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        md_count += 1
                        md_size += st.st_size
                        h = _mix64(f"F:{rel_dir}/{name}:{st.st_size}:{st.st_mtime_ns}:{st.st_mode}".encode("utf-8", "surrogateescape"))
                        md_xor ^= h
                        md_sum = (md_sum + h) & 0xFFFFFFFFFFFFFFFF
        except OSError:
            continue

    cfg_xor = 0
    for name in _CONFIG_FILES:
        p = os.path.join(root, name)
        try:
            st = os.lstat(p)
            cfg_xor ^= _mix64(f"C:{name}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8"))
        except FileNotFoundError:
            pass
        except OSError:
            cfg_xor ^= 1
    if state is not None:
        state_root = os.fspath(Path(state).resolve())
        for name in _STATE_CONFIG_FILES:
            p = os.path.join(state_root, name)
            try:
                st = os.lstat(p)
                cfg_xor ^= _mix64(f"SC:{name}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8"))
            except FileNotFoundError:
                pass
            except OSError:
                cfg_xor ^= 1

    return {
        "schema": 1,
        "md_count": md_count,
        "md_size": md_size,
        "md_xor": md_xor,
        "md_sum": md_sum,
        "dir_count": dir_count,
        "dir_xor": dir_xor,
        "cfg_xor": cfg_xor,
    }


def _atomic_write_json(path: Path, data: dict) -> None:
    if path.is_symlink():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(data, separators=(",", ":")) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".vesper-fp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def save_vault_signature(vault: Path | str, state: Path | str) -> None:
    """Persist the current clean vault signature in state/vault-sig.json."""
    try:
        state_path = Path(state)
        if state_path.is_symlink() or not state_path.is_dir():
            return
        sig = vault_signature(vault, state_path)
        sig["saved_at"] = time.time()
        _atomic_write_json(state_path / VAULT_SIG_FILE, sig)
    except OSError:
        pass


def vault_is_clean(vault: Path | str, state: Path | str, *, max_age: float = 300.0) -> bool:
    """True when memory.sqlite3 exists, no hook-error is pending, and vault_signature matches."""
    try:
        state_path = Path(state)
        if not (state_path / "memory.sqlite3").is_file():
            return False
        if (state_path / "hook-error.json").exists():
            return False
        sig_path = state_path / VAULT_SIG_FILE
        if sig_path.is_symlink() or not sig_path.is_file():
            return False
        saved = json.loads(sig_path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or saved.get("schema") != 1:
            return False
        saved_at = saved.get("saved_at")
        if not isinstance(saved_at, (int, float)) or (time.time() - saved_at) > max_age:
            return False
        cur = vault_signature(vault, state_path)
        return all(saved.get(k) == cur[k] for k in ("md_count", "md_size", "md_xor", "md_sum", "dir_count", "dir_xor", "cfg_xor"))
    except (OSError, ValueError, TypeError):
        return False


def load_stat_cache(state: Path | str) -> dict:
    """Load {rel_source: [mtime_ns, st_size, sha256]} fast stat cache from state."""
    try:
        p = Path(state) / STAT_CACHE_FILE
        if p.is_symlink() or not p.is_file():
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
        entries = data.get("entries") if isinstance(data, dict) and data.get("schema") == 1 else None
        return entries if isinstance(entries, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_stat_cache(state: Path | str, entries: dict) -> None:
    """Best-effort atomic write of the stat cache (skipped on read-only state)."""
    try:
        state_path = Path(state)
        if state_path.is_symlink() or not state_path.is_dir():
            return
        _atomic_write_json(state_path / STAT_CACHE_FILE, {"schema": 1, "entries": entries})
    except OSError:
        pass


# Lightweight hot-path mirrors of companion helpers so UserPromptSubmit avoids importing 147 KB companion.py.
CLIENT_TEXT_LIMITS = {'claude': (10000, 'utf-16'), 'codex': (10000, 'utf-8')}
CLIENT_HEADROOM = 500
_FOLD_TR = str.maketrans({'ı': 'i', 'İ': 'i', 'ş': 's', 'Ş': 's', 'ğ': 'g', 'Ğ': 'g',
                          'ç': 'c', 'Ç': 'c', 'ö': 'o', 'Ö': 'o', 'ü': 'u', 'Ü': 'u'})
_RELEVANT_DIRECT = re.compile(
    r'(?i)(son (oturum|konuş)|geçen (sefer|oturum|konuş)|ner(?:e)?de kal(?:dık|dıydık|mıştık|dığım|dım|dıydım|mıştım|mışız|mışım|dıysak|dıysam|dik|diydik|mistik|digim|dim|diydim|mistim|misiz|misim|diysak|diysam)(?!l[ae]r)|ne (yaptık|yapmıştık)|beni (tanı|hatırla)|kişili|tercihlerim|sen kimsin|kim olduğunu|last (session|time)|previous session|where (did we|we) leave|remember me|personality|my (preferences|name)|who (am i|are you))'
)
_RETURNING = re.compile(
    r'\b(?:ne(?:ler)? (?:yaptik|yapmistik|yapiyorduk)|nere?deydik|kaldigimiz (?:yer|konu)'
    r'|son durum(?:umuz)? (?:ne|nedir|neydi)\b|ne olmustu|(?:tatil|izin)den don(?:dum|duk)\b'
    r'|kisilig|what (?:did|have) we (?:do|done|work(?:ed)? on)|what were we (?:doing|working on)'
    r'|where were we|catch me up)'
)


def client_size(harness, text):
    limit = CLIENT_TEXT_LIMITS.get(harness)
    if not limit:
        return None
    return len(text.encode('utf-16-le')) // 2 if limit[1] == 'utf-16' else len(text.encode('utf-8'))


def client_budget(harness, chars):
    limit = CLIENT_TEXT_LIMITS.get(harness)
    return min(chars, limit[0] - CLIENT_HEADROOM) if limit else chars


def client_rebudget(harness, budget, text):
    limit = CLIENT_TEXT_LIMITS.get(harness)
    size = client_size(harness, text) if limit else None
    if size is None or size <= limit[0]:
        return None
    return min(budget, len(text)) * limit[0] // size


def fit_client(harness, text):
    limit = CLIENT_TEXT_LIMITS.get(harness)
    if not limit:
        return text
    widest = 2 if limit[1] == 'utf-16' else 4
    over = client_size(harness, text) - limit[0]
    while over > 0:
        text = text[:len(text) - max(1, over // widest)]
        over = client_size(harness, text) - limit[0]
    return text


def receipt_header(session):
    now = datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %z')
    return f'Receipt session={session}; now={now}; '


def relevant(query):
    if not query:
        return False
    if _RELEVANT_DIRECT.search(query):
        return True
    decomposed = unicodedata.normalize('NFKD', query.translate(_FOLD_TR))
    folded = ''.join(c for c in decomposed if not unicodedata.combining(c)).lower()
    return bool(_RETURNING.search(folded))


def jev_auto_context_enabled(state: Path | str) -> bool:
    """Fast zero-heavy-import check matching jev.auto_context's config gate.

    Returns False without importing beyin.jev or beyin.secrets when jev.json is missing,
    disabled (`mode == 'off'`), malformed, or does not enable the `auto_context` feature.
    """
    try:
        path = Path(state) / "jev.json"
        if path.is_symlink() or not path.is_file():
            return False
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return False
        mode = data.get("mode", "off")
        if mode not in ("shadow", "on"):
            return False
        features = data.get("features")
        if not isinstance(features, (list, tuple, set)):
            return False
        return "auto_context" in features
    except (OSError, ValueError, TypeError):
        return False


def companion_enabled_fast(vault):
    """Same contract as companion.enabled(vault) without importing 147 KB companion.py."""
    try:
        (Path(vault) / '.vesper-parts.json').lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        from vesper.parts import read_switches, stopped
        return 'seed/companion' not in stopped(read_switches(vault))
    except Exception:
        return False
