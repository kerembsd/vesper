"""Minimal, high-craft terminal formatters for Vesper (stdlib only, Layer 0)."""
from __future__ import annotations

import os
import re
import sys
import textwrap
import unicodedata

# Bidirectional overrides can reorder terminal text (Trojan Source); Cc covers ESC/BEL.
_BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_BLOCK_CONTROLS = {
    code: "?"
    for code in [*range(0x20), *range(0x7F, 0xA0), *map(ord, _BIDI_CONTROLS)]
    if code not in (0x09, 0x0A)
}

_CLIENT_LABELS = {
    "claude": "Claude Code",
    "codex": "Codex",
    "antigravity": "Antigravity",
}

_JEV_MODES = {"off": "off", "shadow": "shadow", "on": "on"}


def supports_color(stream=None, *, no_color: bool = False) -> bool:
    """Return True only for interactive color-capable terminals without NO_COLOR."""
    if no_color or os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    target = sys.stdout if stream is None else stream
    return bool(hasattr(target, "isatty") and target.isatty())


def sanitize_inline(value) -> str:
    """One safe terminal line: folds newlines and neutralizes control and bidi characters."""
    text = str(value if value is not None else "?").replace("\r\n", "\n")
    return "".join(
        " / "
        if ch in "\n\r\u2028\u2029\x85"
        else " "
        if ch == "\t"
        else "?"
        if unicodedata.category(ch) == "Cc" or ch in _BIDI_CONTROLS
        else ch
        for ch in text
    )


def sanitize_block(value) -> str:
    """Multi-line safe terminal text: keeps newlines and tabs, neutralizes all other controls."""
    return str(value if value is not None else "?").replace("\r\n", "\n").translate(_BLOCK_CONTROLS)


def _fmt_int(value: int) -> str:
    return f"{int(value):,}"


def _fmt_bytes(num_bytes: int | float) -> str:
    size = max(0.0, float(num_bytes))
    if size < 1024:
        return f"{int(size)} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _fmt_ms(elapsed_ms: float | None) -> str:
    if elapsed_ms is None:
        return ""
    if elapsed_ms >= 1000:
        return f"{elapsed_ms / 1000:.2f} s"
    return f"{int(round(elapsed_ms))} ms"


class _Style:
    """Subtle ANSI styling that degrades cleanly to plain text."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def _wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def ok(self, text: str) -> str:
        return self._wrap("32", text)

    def warn(self, text: str) -> str:
        return self._wrap("33", text)

    def accent(self, text: str) -> str:
        return self._wrap("1;36", text)


def _format_clients_row(result: dict) -> str:
    lifecycle = result.get("lifecycle")
    if not isinstance(lifecycle, dict) or not lifecycle:
        return "Claude Code · Codex · Antigravity"
    ordered = [c for c in ("claude", "codex", "antigravity") if c in lifecycle]
    for name in lifecycle:
        if name not in ordered:
            ordered.append(name)
    active = []
    idle = []
    issues = []
    for name in ordered:
        details = lifecycle.get(name) if isinstance(lifecycle.get(name), dict) else {}
        st = details.get("status") or "never_seen"
        label = _CLIENT_LABELS.get(name, sanitize_inline(name))
        if st in ("error", "warning", "needs_attention"):
            issues.append(label)
        elif st == "observed_metadata":
            active.append(label)
        else:
            idle.append(label)
    names = " · ".join(_CLIENT_LABELS.get(n, sanitize_inline(n)) for n in ordered)
    if issues:
        return f"{names}  ({len(issues)} need attention)"
    if active and not idle:
        return f"{names}  ({len(active)}/{len(ordered)} active)"
    if active:
        return f"{names}  ({len(active)}/{len(ordered)} seen)"
    return f"{names}  (awaiting first session)"


def _format_index_row(result: dict) -> str:
    parts = []
    indexed_notes = result.get("indexed_notes")
    if isinstance(indexed_notes, int) and not isinstance(indexed_notes, bool):
        unit = "note" if indexed_notes == 1 else "notes"
        parts.append(f"{_fmt_int(indexed_notes)} {unit}")
    storage = result.get("state_storage")
    if isinstance(storage, dict) and isinstance(storage.get("database_bytes"), (int, float)):
        parts.append(_fmt_bytes(storage["database_bytes"]))
    pending = result.get("pending_events") or 0
    sync_status = result.get("sync_status")
    if sync_status in ("conflict", "degraded", "error"):
        parts.append("sync warning")
    elif pending > 0:
        unit = "event" if pending == 1 else "events"
        parts.append(f"{_fmt_int(pending)} pending {unit}")
    elif parts:
        parts.append("up to date")
    else:
        parts.append("ready")
    return " · ".join(parts)


def _format_memory_row(result: dict) -> str:
    hygiene = result.get("companion_hygiene")
    if not isinstance(hygiene, dict):
        return "ready"
    if hygiene.get("status") == "off":
        return "off"
    if hygiene.get("status") == "unavailable":
        return "unavailable"
    over = [name for name in (hygiene.get("over_limit") or []) if isinstance(name, str)]
    if over:
        joined = ", ".join(sanitize_inline(n) for n in over[:3])
        unit = "file" if len(over) == 1 else "files"
        return f"{len(over)} {unit} over limit ({joined})"
    files = hygiene.get("files") if isinstance(hygiene.get("files"), dict) else {}
    bits = []
    for key, short in (("Session.md", "Session"), ("Threads.md", "Threads")):
        entry = files.get(key)
        if isinstance(entry, dict) and isinstance(entry.get("chars"), int) and isinstance(entry.get("limit"), int) and entry["limit"] > 0:
            bits.append(f"{short} {_fmt_int(entry['chars'])}/{_fmt_int(entry['limit'])}")
    ok_label = "within limits"
    if bits:
        return f"{ok_label}  (" + " · ".join(bits) + ")"
    return ok_label


def _format_context_row(result: dict) -> str:
    prefs = result.get("preferences")
    if not isinstance(prefs, dict):
        return "unreadable preferences"
    mode = sanitize_inline(prefs.get("context_mode", "turn"))
    chars = prefs.get("context_chars")
    chars_txt = f"{_fmt_int(chars)} chars" if isinstance(chars, int) else "?"
    sec = "secret filter on" if prefs.get("secret_filter", True) else "secret filter off"
    return f"{mode} · {chars_txt} · {sec}"


def _format_jev_row(result: dict) -> str:
    jev = result.get("jev")
    if not isinstance(jev, dict):
        return "off (optional)"
    mode = jev.get("mode", "off")
    provider = jev.get("provider")
    if jev.get("kill_switch_source") == "env" and jev.get("saved_mode", "off") != "off":
        return "disabled in shell (VESPER_JEV_DISABLE=1)"
    if mode == "off":
        return "off (optional)"
    if provider == "laya" and mode in ("shadow", "on"):
        mode_label = "shadow (only)"
    else:
        mode_label = _JEV_MODES.get(mode, sanitize_inline(mode))
    calls = (jev.get("last_24h") or {}).get("calls", 0)
    prov_txt = f" · {sanitize_inline(provider)}" if provider else ""
    unit = "call" if calls == 1 else "calls"
    return f"{mode_label}{prov_txt} · {_fmt_int(calls)} {unit} (24h)"


def format_doctor_card(
    result: dict,
    *,
    installed_version: str | None = None,
    vault_name: str | None = None,
    attention_count: int = 0,
    issue_lines: list[str] | tuple[str, ...] = (),
    use_color: bool = False,
) -> str:
    """Render a minimal, single-screen health card for `vesper.py` / `vesper.py doctor`."""
    st = _Style(use_color)
    ver = sanitize_inline(installed_version or "?")
    lines = [st.bold(f"Vesper · {ver}")]

    if attention_count == 0:
        lines.append(f"{st.ok('●')} All good")
    else:
        unit = "item needs" if attention_count == 1 else "items need"
        lines.append(f"{st.warn('▲')} {attention_count} {unit} attention")

    rows: list[tuple[str, str]] = []
    if vault_name:
        rows.append(("Vault", sanitize_inline(vault_name)))
    rows.append(("Clients", _format_clients_row(result)))
    rows.append(("Index", _format_index_row(result)))
    rows.append(("Memory", _format_memory_row(result)))
    rows.append(("Context", _format_context_row(result)))
    rows.append(("Jev", _format_jev_row(result)))

    cov = result.get("receipt_coverage")
    if isinstance(cov, dict) and (cov.get("total") or 0) > 0:
        ratio = cov.get("ratio")
        pct = int(round(ratio * 100)) if ratio is not None else 0
        rows.append(("Receipts", f"{pct}% ({cov.get('covered', 0)}/{cov.get('total', 0)} sessions)"))

    lines.append("")
    label_width = 12
    for label, value in rows:
        padded = label.ljust(label_width)
        lines.append(f"  {st.dim(padded)}{value}")

    cleaned_issues = [sanitize_inline(line) for line in issue_lines if line and str(line).strip()]
    if cleaned_issues:
        lines.append("")
        lines.append(st.warn("Attention"))
        for item in cleaned_issues:
            lines.append(f"  {st.warn('·')} {item}")
        lines.append("")
        lines.append(st.dim("  Details: python3 vesper.py doctor --verbose  ·  JSON: --json"))

    return "\n".join(lines)


def format_sync_summary(
    result: dict,
    *,
    elapsed_ms: float | None = None,
    extra_lines: list[str] | tuple[str, ...] = (),
    use_color: bool = False,
) -> str:
    """Render a crisp single-line summary for `vesper.py sync` (plus warnings only if any)."""
    st = _Style(use_color)
    status = str(result.get("status") or "succeeded")
    indexed = result.get("indexed")
    deleted = result.get("deleted") or 0
    conflicts = result.get("conflicts") or []
    warnings = result.get("warnings") or []

    metrics: list[str] = []
    if isinstance(indexed, int):
        unit = "note" if indexed == 1 else "notes"
        metrics.append(f"{_fmt_int(indexed)} {unit}")
    if isinstance(deleted, int) and deleted > 0:
        metrics.append(f"{_fmt_int(deleted)} removed")

    passages = result.get("passages")
    if isinstance(passages, dict):
        p_status = passages.get("status")
        if p_status == "complete":
            recs = passages.get("records", 0)
            unit = "passage" if recs == 1 else "passages"
            metrics.append(f"{_fmt_int(recs)} {unit}")
        elif p_status == "pending":
            metrics.append("passage cache incomplete")
        elif p_status:
            err = sanitize_inline(passages.get("error", p_status))
            metrics.append(f"passage error: {err}")

    if conflicts:
        unit = "conflict" if len(conflicts) == 1 else "conflicts"
        metrics.append(f"{len(conflicts)} {unit}")
    if status != "succeeded" and warnings:
        unit = "warning" if len(warnings) == 1 else "warnings"
        metrics.append(f"{len(warnings)} {unit}")

    time_txt = _fmt_ms(elapsed_ms)
    if time_txt:
        metrics.append(time_txt)

    detail = " · ".join(metrics)
    if status == "succeeded":
        title = f"{st.ok('●')} Sync complete"
    elif status == "conflict":
        title = f"{st.warn('▲')} Sync stopped on conflict"
    else:
        title = f"{st.warn('▲')} Sync completed with warnings"

    header = title + (f"  {st.dim('·')}  {detail}" if detail else "")
    lines = [header]
    cleaned_extra = [sanitize_inline(line) for line in extra_lines if line and str(line).strip()]
    if cleaned_extra:
        lines.append("")
        for item in cleaned_extra:
            lines.append(f"  {st.dim('·')} {item}")
    return "\n".join(lines)


def _extract_title(record: dict) -> str:
    source = str(record.get("source") or "")
    title = str(record.get("title") or "").strip()
    if title:
        return sanitize_inline(title)
    text = str(record.get("text") or "")
    for raw_line in text.splitlines()[:4]:
        line = raw_line.strip()
        if line.startswith("# "):
            heading = line[2:].strip()
            if heading:
                return sanitize_inline(heading)
    if source:
        stem = source.rsplit("/", 1)[-1]
        if stem.lower().endswith(".md"):
            stem = stem[:-3]
        return sanitize_inline(stem)
    return "Note"


def _highlight_terms(text: str, query: str, style: _Style) -> str:
    if not style.enabled:
        return text
    tokens = sorted(
        {t for t in re.findall(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü]{3,}", query)},
        key=len,
        reverse=True,
    )
    if not tokens:
        return text
    pattern = re.compile("|".join(re.escape(tok) for tok in tokens[:8]), re.IGNORECASE)
    return pattern.sub(lambda m: style.accent(m.group(0)), text)


def _clean_excerpt(text: str, *, max_chars: int = 240, max_lines: int = 3) -> list[str]:
    safe = sanitize_block(text).strip()
    if not safe:
        return []
    raw_lines = [line.strip() for line in safe.splitlines() if line.strip()]
    if len(raw_lines) > 1 and raw_lines[0].startswith("# "):
        raw_lines = raw_lines[1:]
    cleaned_lines = []
    for line in raw_lines:
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"\*\*([^*]+)\*\*", r"\1", line)
        cleaned_lines.append(line)
    joined = " ".join(cleaned_lines)
    joined = re.sub(r"\s+", " ", joined).strip()
    if len(joined) > max_chars:
        cut = joined[: max_chars - 1].rsplit(" ", 1)[0] or joined[: max_chars - 1]
        joined = cut.rstrip(" ,;:-") + "…"
    wrapped = textwrap.wrap(joined, width=78)
    if len(wrapped) > max_lines:
        wrapped = wrapped[:max_lines]
        if not wrapped[-1].endswith("…"):
            wrapped[-1] = wrapped[-1].rstrip(" .,:;-") + "…"
    return wrapped


def format_search_results(
    query: str,
    records: list[dict],
    *,
    elapsed_ms: float | None = None,
    project: str | None = None,
    client: str | None = None,
    use_color: bool = False,
) -> str:
    """Render minimal, scannable search results for `vesper.py search` / `ara`."""
    st = _Style(use_color)
    meta_parts = []
    if client:
        meta_parts.append(_CLIENT_LABELS.get(client, sanitize_inline(client)))
    if project:
        meta_parts.append(f"project: {sanitize_inline(project)}")
    time_txt = _fmt_ms(elapsed_ms)
    if time_txt:
        meta_parts.append(time_txt)
    meta = f"  {st.dim('· ' + ' · '.join(meta_parts))}" if meta_parts else ""

    if not records:
        return f"{st.dim('○')} No matches found{meta}"

    unit = "result" if len(records) == 1 else "results"
    lines = [f"{st.ok('●')} {len(records)} {unit}{meta}"]
    for idx, rec in enumerate(records, 1):
        title = _extract_title(rec)
        source = sanitize_inline(rec.get("source") or "")
        lines.append("")
        header = f"  {st.dim(f'{idx}.')} {st.bold(title)}"
        if source:
            header += f"  {st.dim(source)}"
        lines.append(header)
        for excerpt_line in _clean_excerpt(rec.get("text") or ""):
            lines.append("     " + _highlight_terms(excerpt_line, query, st))
    return "\n".join(lines)
