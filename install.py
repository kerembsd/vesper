#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8-sig").strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="install.py",
        allow_abbrev=False,
        description="Vesper installer.",
    )
    parser.add_argument("--vault", required=True)
    parser.add_argument("--state", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--uninstall", action="store_true")
    parser.add_argument("--rebind-state", action="store_true")
    parsed = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from vesper import install as installer
    try:
        if parsed.plan:
            plan = installer.install(
                Path(parsed.vault), Path(parsed.state),
                plan_only=True, version=VERSION, rebind_state=parsed.rebind_state,
            )
            print(json.dumps(installer.plan_report(plan), ensure_ascii=False, indent=2))
            return 0
        result = installer.install(
            Path(parsed.vault), Path(parsed.state),
            uninstall=parsed.uninstall, version=VERSION, rebind_state=parsed.rebind_state,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
