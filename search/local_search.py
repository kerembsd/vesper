"""Offline read-only local search launcher for Vesper (Claude Code, Codex, Antigravity)."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path


def _lang() -> str:
    raw = os.environ.get("VESPER_LANG") or ""
    if not raw:
        for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
            val = os.environ.get(var, "")
            if val:
                raw = val
                break
    return "tr" if raw.strip().lower().startswith("tr") else "en"


def _msg(en: str, tr: str) -> str:
    return tr if _lang() == "tr" else en


def _discover_vault(explicit: str | None) -> Path | None:
    if explicit:
        return Path(explicit).expanduser().resolve()
    cwd = Path.cwd().resolve()
    for base in (cwd, *cwd.parents):
        if (base / ".vesper-runtime.json").is_file():
            return base
    return None


def _protect_imports(scripts: Path) -> None:
    guard_path = scripts / "vesper" / "import_guard.py"
    if not guard_path.is_file():
        return
    spec = importlib.util.spec_from_file_location("vesper.import_guard", guard_path)
    if spec and spec.loader:
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        if hasattr(guard, "protect"):
            guard.protect(str(scripts))


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--vault", default=None)
    known, forwarded = pre.parse_known_args(raw_argv)

    if any(flag in forwarded for flag in ("-h", "--help")):
        vault = _discover_vault(known.vault)
        if vault is None or not vault.is_dir():
            print(
                _msg(
                    "Usage: local_search.py [--vault VAULT] [--client codex|claude|antigravity] "
                    "[--limit N] [--project NAME] [--json] [--no-color] [query ...]\n"
                    "Note: Inside an installed vault you can also run `python3 vesper.py search [query]`.",
                    "Kullanım: local_search.py [--vault KASA] [--client codex|claude|antigravity] "
                    "[--limit N] [--project AD] [--json] [--no-color] [sorgu ...]\n"
                    "Not: Kurulu kasada doğrudan `python3 vesper.py ara [sorgu]` de kullanılabilir.",
                )
            )
            return 0

    vault = _discover_vault(known.vault)
    if vault is None or not vault.is_dir():
        print(
            _msg(
                "Vault not found. Specify the vault folder with --vault /path/to/vault.",
                "Kasa bulunamadı. --vault /yol/kasa ile kasa klasörünü belirtin.",
            ),
            file=sys.stderr,
        )
        return 2

    rt = vault / ".vesper-runtime.json"
    scripts = vault / ".claude" / "scripts"
    try:
        raw = json.loads(rt.read_text(encoding="utf-8-sig"))
        state_val = raw["state"] if isinstance(raw, dict) else None
        if not isinstance(state_val, str) or not state_val:
            raise ValueError("missing state")
        state = Path(state_val).expanduser().resolve()
    except (OSError, ValueError, KeyError, TypeError):
        print(
            _msg(
                f"Invalid or missing .vesper-runtime.json ({vault}). Pass the vault path with --vault.",
                f"Geçersiz veya eksik .vesper-runtime.json ({vault}). --vault ile kasa yolunu verin.",
            ),
            file=sys.stderr,
        )
        return 2

    if not scripts.is_dir():
        print(
            _msg(
                f"Installed .claude/scripts not found: {scripts}",
                f"Kurulu .claude/scripts bulunamadı: {scripts}",
            ),
            file=sys.stderr,
        )
        return 2

    _protect_imports(scripts)
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))

    try:
        from vesper.search_cli import run_search
    except Exception as exc:
        print(
            _msg(
                f"Could not load search module: {exc}",
                f"Arama modülü yüklenemedi: {exc}",
            ),
            file=sys.stderr,
        )
        return 1

    return run_search(vault, state, forwarded, prog="local_search.py")


if __name__ == "__main__":
    raise SystemExit(main())
