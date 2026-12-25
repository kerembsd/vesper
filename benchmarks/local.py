"""Run from a checkout with python3 benchmarks/local.py. No live vault is used."""
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

INSTALL = Path(__file__).resolve().parents[1] / "install.py"


def benchmark(size):
    with tempfile.TemporaryDirectory(prefix="vesper-bench-") as tmp:
        home = Path(tmp).resolve()
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("VESPER_", "CODEX_", "CLAUDE_", "GEMINI_", "BEYIN_"))}
        env.update(HOME=str(home), USERPROFILE=str(home), XDG_STATE_HOME=str(home / "xdg"),
                   PYTHONUTF8="1", PYTHONHASHSEED="42", PYTHONDONTWRITEBYTECODE="1")
        vault, state = home / "vault", home / "state"
        notes = vault / "notes"
        notes.mkdir(parents=True)

        def run(*args):
            start = time.monotonic()
            proc = subprocess.run([sys.executable, "-B", *args], cwd=vault, env=env, check=True,
                                  stdout=subprocess.PIPE, encoding="utf-8", timeout=120)
            return (time.monotonic() - start) * 1000, json.loads(proc.stdout)

        run(str(INSTALL), "--vault", str(vault), "--state", str(state))
        target = "record-0045.md"
        for i in range(size):
            path = notes / f"record-{i:04}.md"
            header = f"---\ntitle: Tasarım kararı {i}\nproject: grup{i % 10}\n---\n# Tasarım kararı {i}\n"
            topic = "Pusulamercek yol haritası\n" if path.name == target else ""
            body = "Arşiv kaydı ve mimari tercihler. Ekibin günlük çalışmaları için planlama ve kaynak yönetimi ele alındı.\n"
            path.write_text(header + topic + body * 6 + f"\nDetay {i}.\n", encoding="utf-8")
        elapsed, result = run("vesper.py", "sync", "--passages")
        if result["search"]["status"] != "complete" or result["passages"]["status"] != "complete":
            raise RuntimeError("Cache preparation did not finish")
        times = {"notes": size, "initial_ms": round(elapsed, 1)}

        def sample(label, *args):
            rows = [run("vesper.py", *args) for _ in range(5)]
            if "pusulamercek" in args:
                for _, payload in rows:
                    if payload["records"][0]["source"] != "notes/" + target:
                        raise RuntimeError("Unexpected first source")
            times[label + "_ms"] = round(median(t for t, _ in rows), 1)

        sample("search", "search", "--json", "pusulamercek")
        run("vesper.py", "context", "pusulamercek")
        time.sleep(2.1)  # Let the file signatures settle before timing unchanged sync.
        run("vesper.py", "sync")
        sample("sync", "sync")
        sample("project", "search", "--project", "grup5", "--json", "pusulamercek")
        sample("common", "search", "--json", "mimari")
        sample("context", "context", "pusulamercek")
        return times


if __name__ == "__main__":
    for count in (100, 1000, 3000):
        print(json.dumps(benchmark(count)), flush=True)
