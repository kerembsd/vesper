"""Built-in read-only local search CLI (`vesper.py search` / `ara`) for Vesper."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

from vesper.core import MemoryStore, context_project
from vesper.formatters import detect_lang, format_search_results, sanitize_inline, supports_color
import vesper.preferences as preferences

VALID_CLIENTS = ("codex", "claude", "antigravity")


def _print_json(payload: dict, stream=None) -> None:
    target = sys.stdout if stream is None else stream
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=target)


def _search_once(
    store: MemoryStore,
    vault: Path,
    query: str,
    *,
    client: str,
    limit: int,
    explicit_project: str | None,
    budget_chars: int,
) -> dict:
    started = time.perf_counter()
    project = explicit_project
    if project is None:
        try:
            project = context_project(vault, query)
        except (ValueError, OSError):
            project = None
    result = store.context_for(
        client,
        query,
        explicit=True,
        strict=False,
        project=project,
        limit=limit,
        budget_chars=budget_chars,
        write_passages=False,
    )
    records = list(result.get("records") or [])[:limit]
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
    return {
        "query": query,
        "client": client,
        "project": project,
        "elapsed_ms": elapsed_ms,
        "count": len(records),
        "records": records,
    }


def _msg(lang: str, en: str, tr: str) -> str:
    return tr if lang == "tr" else en


class _SearchParser(argparse.ArgumentParser):
    def __init__(self, *args, json_mode: bool = False, **kwargs) -> None:
        self._json_mode = json_mode
        super().__init__(*args, **kwargs)

    def error(self, message: str):
        if self._json_mode:
            _print_json({"error": "SystemExit", "message": message}, sys.stderr)
            raise SystemExit(2)
        super().error(message)


def build_parser(
    prog: str = "vesper.py search",
    lang: str | None = None,
    *,
    json_mode: bool = False,
) -> argparse.ArgumentParser:
    resolved = detect_lang(lang)
    parser = _SearchParser(
        prog=prog,
        json_mode=json_mode,
        description=_msg(
            resolved,
            "Offline, read-only search across your local Vesper vault.",
            "Yerel Vesper kasasında çevrimdışı ve salt-okunur arama.",
        ),
    )
    parser.add_argument(
        "--client",
        choices=VALID_CLIENTS,
        default="codex",
        help=_msg(resolved, "Client profile (default: codex)", "İstemci profili (varsayılan: codex)"),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=8,
        help=_msg(resolved, "Max results (1..30, default: 8)", "En fazla sonuç sayısı (1..30, varsayılan: 8)"),
    )
    parser.add_argument(
        "--project",
        default=None,
        help=_msg(resolved, "Restrict results to a project scope", "Belirli bir proje kapsamıyla sınırla"),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help=_msg(resolved, "Machine-readable JSON output", "Makine okunur JSON çıktısı"),
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help=_msg(resolved, "Disable terminal colors", "Terminal renklerini kapat"),
    )
    parser.add_argument(
        "query",
        nargs="*",
        help=_msg(
            resolved,
            "One-shot query (omit to open interactive search)",
            "Tek seferlik sorgu (boş bırakılırsa etkileşimli arama açılır)",
        ),
    )
    return parser


def run_search(
    vault: Path,
    state: Path,
    argv: list[str],
    *,
    force_json: bool = False,
    prog: str = "vesper.py search",
) -> int:
    """Execute `vesper.py search` / `ara` against an existing vault and external state directory."""
    lang = detect_lang()
    json_hint = bool(force_json or "--json" in argv)
    parser = build_parser(prog=prog, lang=lang, json_mode=json_hint)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    as_json = bool(force_json or args.json)
    if not 1 <= args.limit <= 30:
        msg = _msg(lang, "--limit must be between 1 and 30.", "--limit 1 ile 30 arasında olmalıdır.")
        if as_json:
            _print_json({"error": "ValueError", "message": msg}, sys.stderr)
        else:
            print(msg, file=sys.stderr)
        return 2

    vault = vault.expanduser().resolve()
    state = state.expanduser().resolve()
    if state == vault or vault in state.parents:
        msg = _msg(lang, "State directory must be outside the vault.", "Durum (state) klasörü kasanın dışında olmalıdır.")
        if as_json:
            _print_json({"error": "InvalidStatePath", "message": msg}, sys.stderr)
        else:
            print(msg, file=sys.stderr)
        return 2

    db_path = state / "memory.sqlite3"
    if not db_path.is_file():
        msg = _msg(
            lang,
            "Local index has not been built yet. Run first: python3 vesper.py sync",
            "Yerel indeks henüz oluşturulmadı. Önce çalıştırın: python3 vesper.py sync",
        )
        if as_json:
            _print_json({"error": "IndexMissing", "message": msg, "state": str(state)}, sys.stderr)
        else:
            print(msg, file=sys.stderr)
        return 1

    try:
        budget = int(preferences.read(vault).get("context_chars", 5000))
    except (OSError, ValueError, KeyError, TypeError):
        budget = 5000

    try:
        store = MemoryStore(state, vault, read_only=True)
    except (sqlite3.Error, ValueError, OSError) as exc:
        msg = _msg(
            lang,
            f"Could not open database read-only: {sanitize_inline(exc)}",
            f"Veritabanı salt-okunur açılamadı: {sanitize_inline(exc)}",
        )
        if as_json:
            _print_json({"error": type(exc).__name__, "message": msg}, sys.stderr)
        else:
            print(msg, file=sys.stderr)
        return 1

    use_color = supports_color(sys.stdout, no_color=args.no_color) and not as_json
    one_shot = bool(args.query)

    try:
        if one_shot:
            query = " ".join(args.query).strip()
            if not query:
                msg = _msg(lang, "Search query cannot be empty.", "Arama sorgusu boş olamaz.")
                if as_json:
                    _print_json({"error": "EmptyQuery", "message": msg}, sys.stderr)
                else:
                    print(msg, file=sys.stderr)
                return 2
            try:
                payload = _search_once(
                    store,
                    vault,
                    query,
                    client=args.client,
                    limit=args.limit,
                    explicit_project=args.project,
                    budget_chars=budget,
                )
            except (sqlite3.Error, ValueError, OSError) as exc:
                msg = _msg(lang, f"Search error: {sanitize_inline(exc)}", f"Arama hatası: {sanitize_inline(exc)}")
                if as_json:
                    _print_json({"error": type(exc).__name__, "message": msg}, sys.stderr)
                else:
                    print(msg, file=sys.stderr)
                return 1
            if as_json:
                _print_json(payload)
            else:
                print(
                    format_search_results(
                        query,
                        payload["records"],
                        elapsed_ms=payload["elapsed_ms"],
                        project=payload["project"],
                        client=args.client,
                        use_color=use_color,
                    )
                )
            return 0

        # Interactive REPL mode (never print prompts to stdout in JSON mode).
        if not as_json:
            if lang == "tr":
                print(f"Vesper · yerel arama ({vault.name})  [çıkış: Enter]")
            else:
                print(f"Vesper · local search ({vault.name})  [exit: Enter]")
        prompt_str = "" if as_json else ("\nara › " if lang == "tr" else "\nsearch › ")
        while True:
            try:
                raw = input(prompt_str)
            except (EOFError, KeyboardInterrupt):
                if not as_json:
                    print()
                break
            query = raw.strip()
            if not query or query in (":q", "q", "exit", "quit"):
                break
            try:
                payload = _search_once(
                    store,
                    vault,
                    query,
                    client=args.client,
                    limit=args.limit,
                    explicit_project=args.project,
                    budget_chars=budget,
                )
            except (sqlite3.Error, ValueError, OSError) as exc:
                msg = _msg(lang, f"Search error: {sanitize_inline(exc)}", f"Arama hatası: {sanitize_inline(exc)}")
                if as_json:
                    _print_json({"error": type(exc).__name__, "message": msg}, sys.stderr)
                else:
                    print(msg, file=sys.stderr)
                continue
            if as_json:
                _print_json(payload)
            else:
                print()
                print(
                    format_search_results(
                        query,
                        payload["records"],
                        elapsed_ms=payload["elapsed_ms"],
                        project=payload["project"],
                        client=args.client,
                        use_color=use_color,
                    )
                )
        return 0
    finally:
        close = getattr(store, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
