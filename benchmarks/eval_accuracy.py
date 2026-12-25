"""Offline retrieval accuracy, abstention, and context latency benchmark.

Run from a checkout: python3 benchmarks/eval_accuracy.py
Uses a temporary vault and state folder; never touches any live vault.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import tempfile
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL = REPO_ROOT / "install.py"


CORPUS = [
    ("notes/warehouse.md", "Depo Envanteri", "warehouse", "internal",
     "İstanbul deposunda 18.500 adet ambalaj kutusu bekliyor. Haftalık sayım cuma günü yapılır."),
    ("notes/shipping.md", "Kargo Adresi", "ops", "internal",
     "Yeni tedarikçi teslimat adresi Kadıköy rıhtım sokak numara 14 olarak güncellendi."),
    ("notes/database.md", "Veritabanı Seçimi", "backend", "internal",
     "Yerel indeks için harici sunucu yerine SQLite veritabanı ve FTS5 kullanıyoruz."),
    ("notes/roadmap.md", "Q1 Product Roadmap", "product", "internal",
     "Launch v1.0.0 with offline Markdown indexing, SHA-256 verification, and zero dependencies."),
    ("notes/privacy.md", "Privacy Boundary", "security", "internal",
     "All SQLite caches and runtime state remain strictly outside the Obsidian vault."),
    ("notes/auth.md", "Authentication Decision", "backend", "internal",
     "Session tokens expire after 12 hours and rotate on every refresh request."),
    ("notes/backup.md", "Backup Policy", "ops", "internal",
     "Keep a separate encrypted backup of the Markdown vault on an external SSD."),
    ("notes/mobile.md", "iPhone Dictation Flow", "mobile", "internal",
     "Voice notes captured offline on iPhone sync as UTF-8 JSON files through iCloud Drive."),
    ("notes/finance.md", "Monthly Rent Budget", "personal", "private",
     "Apartment rent is 18500 TL due on the first Monday of each month."),
    ("notes/coffee.md", "Roastery Notes", "personal", "internal",
     "Ethiopian washed beans work best at 93C with a 1:16 pour-over ratio."),
    ("notes/turkish-search.md", "Arama Notları", "backend", "internal",
     "Türkçe ekler ve şapkalı harfler için kök eşleştirme ve ASCII normalizasyon aktif."),
    ("notes/release.md", "Release Checklist", "product", "internal",
     "Verify SHA-256 checksums and run macOS, Linux, and Windows smoke tests before tagging."),
]

POSITIVE_QUERIES = [
    ("depodaki ambalaj", "notes/warehouse.md"),
    ("depo 18500", "notes/warehouse.md"),
    ("tedarikçi adresi", "notes/shipping.md"),
    ("veri tabanı FTS5", "notes/database.md"),
    ("veritabanı SQLite", "notes/database.md"),
    ("product roadmap v1.0.0", "notes/roadmap.md"),
    ("Obsidian vault privacy boundary", "notes/privacy.md"),
    ("session tokens rotate refresh", "notes/auth.md"),
    ("encrypted backup external SSD", "notes/backup.md"),
    ("iPhone dictation UTF-8 JSON", "notes/mobile.md"),
    ("Türkçe kök eşleştirme", "notes/turkish-search.md"),
    ("SHA-256 checksums smoke tests", "notes/release.md"),
]

ABSTENTION_QUERIES = [
    "kubernetes helm chart ingress",
    "biçerdöver tamir kılavuzu",
    "graphql federation subgraph schema",
    "mars kolonisi yakıt hesaplama",
    "tensorflow distributed gpu cluster",
    "zencefilli gazoz ihracat faturası",
]


def _git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _cpu_name() -> str:
    if sys.platform == "darwin":
        try:
            return subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
            ).strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return platform.processor() or platform.machine()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="vesper-eval-") as tmp:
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
            PYTHONHASHSEED="42",
            PYTHONDONTWRITEBYTECODE="1",
        )
        vault, state = home / "vault", home / "state"
        vault.mkdir()

        def run(*args: str) -> tuple[float, str]:
            t0 = time.monotonic()
            proc = subprocess.run(
                [sys.executable, "-B", *args],
                cwd=vault,
                env=env,
                check=True,
                stdout=subprocess.PIPE,
                encoding="utf-8",
                timeout=60,
            )
            return (time.monotonic() - t0) * 1000.0, proc.stdout

        run(str(INSTALL), "--vault", str(vault), "--state", str(state))
        for rel, title, project, visibility, body in CORPUS:
            p = vault / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(
                f"---\ntitle: {title}\nproject: {project}\nvisibility: {visibility}\n---\n# {title}\n\n{body}\n",
                encoding="utf-8",
            )
        run("vesper.py", "sync", "--passages")

        hits = 0
        search_ms = []
        context_ms = []
        details = []
        for query, expected in POSITIVE_QUERIES:
            ms, out = run("vesper.py", "search", "--json", query)
            search_ms.append(ms)
            records = json.loads(out).get("records", [])
            top = records[0]["source"] if records else None
            ok = top == expected
            if ok:
                hits += 1
            cms, _cout = run("vesper.py", "context", "--harness", "claude", "--no-sync", query)
            context_ms.append(cms)
            details.append({"query": query, "expected": expected, "top1": top, "hit": ok})

        abstained = 0
        abstention_ms = []
        abstention_details = []
        for query in ABSTENTION_QUERIES:
            ms, out = run("vesper.py", "search", "--json", query)
            abstention_ms.append(ms)
            records = json.loads(out).get("records", [])
            ok = len(records) == 0
            if ok:
                abstained += 1
            abstention_details.append({"query": query, "count": len(records), "abstained": ok})

        result = {
            "commit": _git_commit(),
            "os": platform.platform(),
            "cpu": _cpu_name(),
            "python": platform.python_version(),
            "engine": "SQLite FTS5 + EN/TR stemmer (stdlib-only)",
            "corpus_notes": len(CORPUS),
            "positive_queries": len(POSITIVE_QUERIES),
            "top1_hits": hits,
            "top1_accuracy": round(hits / len(POSITIVE_QUERIES), 4),
            "abstention_queries": len(ABSTENTION_QUERIES),
            "abstained_count": abstained,
            "abstention_rate": round(abstained / len(ABSTENTION_QUERIES), 4),
            "median_search_ms": round(median(search_ms), 1),
            "median_context_no_sync_ms": round(median(context_ms), 1),
            "median_abstention_search_ms": round(median(abstention_ms), 1),
            "details": details,
            "abstention_details": abstention_details,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
