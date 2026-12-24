"""Architecture, DAG, locale, CLI UX, and regression tests for Vesper."""
from __future__ import annotations

import ast
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
KUR = REPO_ROOT / "kur.py"


def _clean_env(home: Path, *, lang: str = "en") -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CLAUDE_", "CODEX_", "ANTIGRAVITY_", "GEMINI_", "BEYIN_"))
    }
    env["HOME"] = str(home)
    env["XDG_STATE_HOME"] = str(home / ".local" / "state")
    env["TMPDIR"] = str(home / "tmp")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["VESPER_LANG"] = lang
    env["NO_COLOR"] = "1"
    return env


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), env=env, text=True, capture_output=True, timeout=30)


class CliArchitectureTest(unittest.TestCase):
    def test_all_beyin_modules_are_strict_dag_and_importable(self) -> None:
        beyin_dir = REPO_ROOT / "beyin"
        py_files = sorted(beyin_dir.glob("*.py"))
        graph: dict[str, list[str]] = {}
        for f in py_files:
            mod = "beyin" if f.stem == "__init__" else f"beyin.{f.stem}"
            src = f.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(f))
            deps: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        if a.name.startswith("beyin."):
                            deps.add(a.name)
                elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("beyin"):
                    if node.module == "beyin":
                        for a in node.names:
                            if (beyin_dir / f"{a.name}.py").exists():
                                deps.add(f"beyin.{a.name}")
                    else:
                        deps.add(node.module)
            deps.discard(mod)
            graph[mod] = sorted(deps)

        white, gray, black = 0, 1, 2
        color = {m: white for m in graph}
        cycles: list[list[str]] = []

        def dfs(u: str, path: list[str]) -> None:
            color[u] = gray
            for v in graph.get(u, []):
                if v not in color:
                    continue
                if color[v] == gray:
                    cycles.append(path[path.index(v):] + [v])
                elif color[v] == white:
                    dfs(v, path + [v])
            color[u] = black

        for m in sorted(graph):
            if color[m] == white:
                dfs(m, [m])
        self.assertEqual(cycles, [], f"circular imports found: {cycles}")

        sys.path.insert(0, str(REPO_ROOT))
        for m in sorted(graph):
            importlib.import_module(m)

    def test_no_stale_beyin_v3_import_guard_paths(self) -> None:
        for rel in ("beyin/cli.py", "beyin/bridge.py", "beyin/hook.py", "beyin/hook_impl.py"):
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("beyin_v3_import_guard.py", text, rel)

    def test_cli_locale_leading_flags_and_disabled_commands(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="vesper-test-cli-"))
        try:
            home = tmp / "home"
            (home / "tmp").mkdir(parents=True)
            vault = tmp / "vault"
            state = tmp / "state"
            vault.mkdir()
            env_en = _clean_env(home, lang="en")
            env_tr = _clean_env(home, lang="tr")
            self.assertEqual(
                _run([sys.executable, "-B", str(KUR), "--vault", str(vault), "--state", str(state)], cwd=REPO_ROOT, env=env_en).returncode,
                0,
            )

            # --version works with and without leading --vault
            v1 = _run([sys.executable, "-B", str(vault / "beyin.py"), "--version", "--json"], cwd=vault, env=env_en)
            v2 = _run([sys.executable, "-B", str(vault / "beyin.py"), "--vault", str(vault), "--version", "--json"], cwd=tmp, env=env_en)
            self.assertEqual(v1.returncode, 0, v1.stderr)
            self.assertEqual(v2.returncode, 0, v2.stderr)
            self.assertEqual(json.loads(v1.stdout), json.loads(v2.stdout))

            # Disabled commands work with leading --vault / --json and respect locale
            for cmd in ("update", "rollback", "recover"):
                res_en = _run([sys.executable, "-B", str(vault / "beyin.py"), "--vault", str(vault), cmd], cwd=tmp, env=env_en)
                self.assertEqual(res_en.returncode, 2)
                self.assertIn("disabled", res_en.stderr)
                res_tr = _run([sys.executable, "-B", str(vault / "beyin.py"), "--vault", str(vault), "--json", cmd], cwd=tmp, env=env_tr)
                self.assertEqual(res_tr.returncode, 2)
                self.assertEqual(json.loads(res_tr.stderr)["error"], "UnsupportedCommand")

            # health / saglik alias must not rewrite option values like `--project health`
            opt = _run([sys.executable, "-B", str(vault / "beyin.py"), "health", "--project", "health"], cwd=vault, env=env_en)
            self.assertNotIn("--project doctor", opt.stderr)

            # human EN vs TR doctor card
            doc_en = _run([sys.executable, "-B", str(vault / "beyin.py"), "--human", "health"], cwd=vault, env=env_en)
            doc_tr = _run([sys.executable, "-B", str(vault / "beyin.py"), "--human", "saglik"], cwd=vault, env=env_tr)
            self.assertEqual(doc_en.returncode, 0, doc_en.stderr)
            self.assertEqual(doc_tr.returncode, 0, doc_tr.stderr)
            self.assertIn("All good", doc_en.stdout)
            self.assertIn("Her şey yolunda", doc_tr.stdout)

            # Actionable lines in compact doctor card follow VESPER_LANG=en
            sys.path.insert(0, str(REPO_ROOT))
            from beyin.entry import _doctor_actionable_lines
            en_lines = _doctor_actionable_lines(
                {"pending_events": 3, "companion_hygiene": {"over_limit": ["Last-Session.md"], "files": {"Last-Session.md": {"chars": 4000, "limit": 3000}}}},
                "python3",
                lang="en",
            )
            self.assertTrue(any("pending session event" in line for line in en_lines), en_lines)
            self.assertTrue(any("Memory limit exceeded" in line for line in en_lines), en_lines)
            self.assertFalse(any("Hafıza sınırı" in line for line in en_lines), en_lines)

            # Verbose doctor uses Vesper branding (not legacy Beyin)
            doc_verbose = _run([sys.executable, "-B", str(vault / "beyin.py"), "--human", "doctor", "--verbose"], cwd=vault, env=env_tr)
            self.assertEqual(doc_verbose.returncode, 0, doc_verbose.stderr)
            self.assertIn("Vesper ", doc_verbose.stdout)
            self.assertNotIn("\nBeyin ", "\n" + doc_verbose.stdout)

            # Standalone Vesper rejects --update-notifications on
            un = _run([sys.executable, "-B", str(vault / "beyin.py"), "preferences", "--update-notifications", "on"], cwd=vault, env=env_en)
            self.assertEqual(un.returncode, 1)
            self.assertIn("disabled in standalone Vesper", un.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
