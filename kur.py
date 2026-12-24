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
        prog="kur.py",
        allow_abbrev=False,
        description="Vesper kurulum aracı.",
    )
    parser.add_argument("--vault", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--rebind-state", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parsed = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from beyin import install as installer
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


if __name__ == "__main__":
    raise SystemExit(main())
