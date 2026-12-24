"""Built-in read-only local search CLI (`beyin.py ara`) for Vesper."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

from beyin.core import MemoryStore, context_project
from beyin.formatters import detect_lang, format_search_results, sanitize_inline, supports_color
import beyin.preferences as preferences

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
        strict=True,
        project=project,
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


def build_parser(prog: str = "beyin.py ara") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Yerel Beyin kasasında çevrimdışı ve salt-okunur arama.",
    )
    parser.add_argument("--client", choices=VALID_CLIENTS, default="codex", help="İstemci profili (varsayılan: codex)")
    parser.add_argument("--limit", type=int, default=8, help="En fazla sonuç sayısı (1..30, varsayılan: 8)")
    parser.add_argument("--project", default=None, help="Belirli bir proje kapsamıyla sınırla")
    parser.add_argument("--json", action="store_true", help="Makine okunur JSON çıktısı")
    parser.add_argument("--no-color", action="store_true", help="Terminal renklerini kapat")
    parser.add_argument("query", nargs="*", help="Tek seferlik sorgu (boş bırakılırsa etkileşimli arama açılır)")
    return parser


def run_search(
    vault: Path,
    state: Path,
    argv: list[str],
    *,
    force_json: bool = False,
    prog: str = "beyin.py ara",
) -> int:
    """Execute `beyin.py ara` against an existing vault and external state directory."""
    parser = build_parser(prog=prog)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    as_json = bool(force_json or args.json)
    if not 1 <= args.limit <= 30:
        msg = "--limit 1 ile 30 arasında olmalıdır."
        if as_json:
            _print_json({"error": "ValueError", "message": msg}, sys.stderr)
        else:
            print(msg, file=sys.stderr)
        return 2

    vault = vault.expanduser().resolve()
    state = state.expanduser().resolve()
    if state == vault or vault in state.parents:
        msg = "Durum (state) klasörü kasanın dışında olmalıdır."
        if as_json:
            _print_json({"error": "InvalidStatePath", "message": msg}, sys.stderr)
        else:
            print(msg, file=sys.stderr)
        return 2

    db_path = state / "memory.sqlite3"
    if not db_path.is_file():
        msg = "Yerel indeks henüz oluşturulmadı. Önce çalıştırın: python3 beyin.py sync"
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
        msg = f"Veritabanı salt-okunur açılamadı: {sanitize_inline(exc)}"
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
                msg = "Arama sorgusu boş olamaz."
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
                msg = f"Arama hatası: {sanitize_inline(exc)}"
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

        # Interactive REPL mode
        lang = detect_lang()
        if not as_json:
            if lang == "tr":
                print(f"Vesper · yerel arama ({vault.name})  [çıkış: Enter]")
            else:
                print(f"Vesper · local search ({vault.name})  [exit: Enter]")
        prompt_str = "\nara › " if lang == "tr" else "\nsearch › "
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
                msg = f"Arama hatası: {sanitize_inline(exc)}"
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
