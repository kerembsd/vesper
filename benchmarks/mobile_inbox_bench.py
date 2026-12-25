"""Benchmark Vesper Mobile Inbox with offline fixtures.

Measures:
- Batch import of 1,000 and 3,000 accumulated notes
- Empty inbox run latency
- Unchanged inbox run latency with 3,000 existing files
- Incremental import of 10 new notes in a 3,000-file inbox
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL = REPO_ROOT / "install.py"


def _make_note(idx: int, uid: str | None = None) -> dict:
    note_id = uid or str(uuid.uuid5(uuid.NAMESPACE_DNS, f"vesper-mobile-bench-{idx}"))
    return {
        "schema": 1,
        "uuid": note_id,
        "captured_at": f"2026-12-20T{(idx // 3600) % 24:02d}:{(idx // 60) % 60:02d}:{idx % 60:02d}Z",
        "title": f"Mobil not {idx}",
        "text": (
            f"Sesli dikte kaydı #{idx}: yerel öncelikli not alma ve iCloud eşitleme testi. "
            "Türkçe karakterler çğıöşü korunmalıdır."
        ),
        "input_mode": "dictation" if idx % 2 == 0 else "text",
        "device": "iPhone",
        "tags": ["bench", f"g{idx % 10}"],
    }


def _write_notes(inbox: Path, start: int, count: int) -> None:
    inbox.mkdir(parents=True, exist_ok=True)
    old_ts = time.time() - 30.0
    for i in range(start, start + count):
        p = inbox / f"note-{i:05d}.json"
        p.write_text(json.dumps(_make_note(i), ensure_ascii=False), encoding="utf-8")
        os.utime(p, (old_ts, old_ts))


def bench(size: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="vesper-mobile-bench-") as tmp:
        home = Path(tmp).resolve()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VESPER_", "CODEX_", "CLAUDE_", "GEMINI_", "BEYIN_"))
        }
        env.update(
            HOME=str(home),
            USERPROFILE=str(home),
            XDG_STATE_HOME=str(home / "xdg"),
            PYTHONUTF8="1",
            PYTHONDONTWRITEBYTECODE="1",
        )
        vault, state, inbox, agents = home / "vault", home / "state", home / "inbox", home / "LaunchAgents"
        vault.mkdir()

        def run(*args: str) -> tuple[float, dict]:
            t0 = time.monotonic()
            proc = subprocess.run(
                [sys.executable, "-B", *args],
                cwd=vault,
                env=env,
                check=True,
                stdout=subprocess.PIPE,
                encoding="utf-8",
                timeout=300,
            )
            return (time.monotonic() - t0) * 1000.0, json.loads(proc.stdout)

        run(str(INSTALL), "--vault", str(vault), "--state", str(state))
        disabled_ms = round(median(run("vesper.py", "mobile-inbox", "run", "--json")[0] for _ in range(5)), 1)
        run(
            "vesper.py",
            "mobile-inbox",
            "enable",
            "--inbox-dir",
            str(inbox),
            "--launch-agents-dir",
            str(agents),
            "--no-launchd",
            "--json",
        )
        inbox.mkdir(parents=True, exist_ok=True)
        empty_ms = round(median(run("vesper.py", "mobile-inbox", "run", "--json")[0] for _ in range(5)), 1)

        _write_notes(inbox, 0, size)
        batch_ms, batch_res = run("vesper.py", "mobile-inbox", "run", "--json")
        if batch_res["counts"]["imported"] != size:
            raise RuntimeError(f"Expected {size} imported, got {batch_res}")

        unchanged_samples = []
        for _ in range(5):
            ms, r = run("vesper.py", "mobile-inbox", "run", "--json")
            if r["status"] != "unchanged":
                raise RuntimeError(f"Expected unchanged, got {r}")
            unchanged_samples.append(ms)
        unchanged_ms = round(median(unchanged_samples), 1)

        _write_notes(inbox, size, 10)
        inc_ms, inc_res = run("vesper.py", "mobile-inbox", "run", "--json")
        if inc_res["counts"]["imported"] != size + 10:
            raise RuntimeError(f"Expected {size + 10} imported, got {inc_res}")

        return {
            "notes": size,
            "disabled_ms": disabled_ms,
            "empty_ms": empty_ms,
            "batch_import_ms": round(batch_ms, 1),
            "unchanged_ms": unchanged_ms,
            "incremental_10_ms": round(inc_ms, 1),
        }


if __name__ == "__main__":
    for n in (1000, 3000):
        print(json.dumps(bench(n)), flush=True)
