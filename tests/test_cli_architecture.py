"""Architecture, DAG, locale, CLI UX, and regression tests for Vesper."""
from __future__ import annotations

import ast
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL = REPO_ROOT / "install.py"


def _clean_env(home: Path, *, tr_locale: bool = False) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CLAUDE_", "CODEX_", "ANTIGRAVITY_", "GEMINI_", "BEYIN_", "VESPER_"))
    }
    env["HOME"] = str(home)
    env["XDG_STATE_HOME"] = str(home / ".local" / "state")
    env["TMPDIR"] = str(home / "tmp")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_COLOR"] = "1"
    if tr_locale:
        env["VESPER_LANG"] = "tr"
        env["LC_ALL"] = "tr_TR.UTF-8"
        env["LC_MESSAGES"] = "tr_TR.UTF-8"
        env["LANG"] = "tr_TR.UTF-8"
    return env


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), env=env, text=True, capture_output=True, timeout=30)


class CliArchitectureTest(unittest.TestCase):
    def test_all_vesper_modules_are_strict_dag_and_importable(self) -> None:
        vesper_dir = REPO_ROOT / "vesper"
        py_files = sorted(vesper_dir.glob("*.py"))
        self.assertGreater(len(py_files), 0)
        graph: dict[str, list[str]] = {}
        for f in py_files:
            mod = "vesper" if f.stem == "__init__" else f"vesper.{f.stem}"
            src = f.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(f))
            deps: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        if a.name.startswith("vesper."):
                            deps.add(a.name)
                elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("vesper"):
                    if node.module == "vesper":
                        for a in node.names:
                            if (vesper_dir / f"{a.name}.py").exists():
                                deps.add(f"vesper.{a.name}")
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

    def test_no_leftover_beyin_imports(self) -> None:
        pattern = re.compile(r"^\s*(?:from\s+beyin(?:\b|\.)|import\s+beyin(?:\b|\.))", re.MULTILINE)
        targets: list[Path] = [REPO_ROOT / "install.py"]
        for d in ("vesper", "search", "tests"):
            root = REPO_ROOT / d
            if root.is_dir():
                targets.extend(sorted(root.rglob("*.py")))
        offenders: list[str] = []
        for path in targets:
            if path.resolve() == Path(__file__).resolve():
                continue
            text = path.read_text(encoding="utf-8")
            if pattern.search(text):
                offenders.append(str(path.relative_to(REPO_ROOT)))
        self.assertEqual(offenders, [], f"leftover beyin imports found in: {offenders}")

    def test_no_stale_beyin_v3_import_guard_paths(self) -> None:
        for rel in ("vesper/cli.py", "vesper/bridge.py", "vesper/hook.py", "vesper/hook_impl.py"):
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("beyin_v3_import_guard.py", text, rel)

    def test_cli_english_only_under_turkish_locale_and_leading_flags(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="vesper-test-cli-"))
        try:
            home = tmp / "home"
            (home / "tmp").mkdir(parents=True)
            vault = tmp / "vault"
            state = tmp / "state"
            vault.mkdir()
            env_en = _clean_env(home)
            env_tr = _clean_env(home, tr_locale=True)
            self.assertEqual(
                _run([sys.executable, "-B", str(INSTALL), "--vault", str(vault), "--state", str(state)], cwd=REPO_ROOT, env=env_en).returncode,
                0,
            )

            # --version works with and without leading --vault
            v1 = _run([sys.executable, "-B", str(vault / "vesper.py"), "--version", "--json"], cwd=vault, env=env_en)
            v2 = _run([sys.executable, "-B", str(vault / "vesper.py"), "--vault", str(vault), "--version", "--json"], cwd=tmp, env=env_en)
            self.assertEqual(v1.returncode, 0, v1.stderr)
            self.assertEqual(v2.returncode, 0, v2.stderr)
            self.assertEqual(json.loads(v1.stdout), json.loads(v2.stdout))

            # Disabled commands work with leading --vault / --json and stay English under Turkish locale
            for cmd in ("update", "rollback", "recover"):
                res_en = _run([sys.executable, "-B", str(vault / "vesper.py"), "--vault", str(vault), cmd], cwd=tmp, env=env_tr)
                self.assertEqual(res_en.returncode, 2)
                self.assertIn("disabled", res_en.stderr)
                self.assertNotIn("devre dışı", res_en.stderr)
                res_json = _run([sys.executable, "-B", str(vault / "vesper.py"), "--vault", str(vault), "--json", cmd], cwd=tmp, env=env_tr)
                self.assertEqual(res_json.returncode, 2)
                self.assertEqual(json.loads(res_json.stderr)["error"], "UnsupportedCommand")

            # health / saglik alias must not rewrite option values like `--project health`
            opt = _run([sys.executable, "-B", str(vault / "vesper.py"), "health", "--project", "health"], cwd=vault, env=env_en)
            self.assertNotIn("--project doctor", opt.stderr)

            # Compact doctor card stays English even under Turkish locale + VESPER_LANG=tr
            doc_en = _run([sys.executable, "-B", str(vault / "vesper.py"), "--human", "health"], cwd=vault, env=env_en)
            doc_tr = _run([sys.executable, "-B", str(vault / "vesper.py"), "--human", "saglik"], cwd=vault, env=env_tr)
            self.assertEqual(doc_en.returncode, 0, doc_en.stderr)
            self.assertEqual(doc_tr.returncode, 0, doc_tr.stderr)
            self.assertIn("All good", doc_en.stdout)
            self.assertIn("All good", doc_tr.stdout)
            self.assertNotIn("Her şey yolunda", doc_tr.stdout)

            # Actionable lines in compact doctor card are always English
            sys.path.insert(0, str(REPO_ROOT))
            from vesper.entry import _doctor_actionable_lines
            en_lines = _doctor_actionable_lines(
                {"pending_events": 3, "companion_hygiene": {"over_limit": ["Session.md"], "files": {"Session.md": {"chars": 4000, "limit": 3000}}}},
                "python3",
            )
            self.assertTrue(any("pending session event" in line for line in en_lines), en_lines)
            self.assertTrue(any("Memory limit exceeded" in line for line in en_lines), en_lines)
            self.assertFalse(any("Hafıza sınırı" in line for line in en_lines), en_lines)

            # Sync, preferences, companion-compact, and verbose doctor stay English under Turkish locale
            for args in (
                ["--human", "sync"],
                ["--human", "preferences"],
                ["--human", "companion-compact", "--dry-run"],
                ["--human", "doctor", "--verbose"],
            ):
                res = _run([sys.executable, "-B", str(vault / "vesper.py"), *args], cwd=vault, env=env_tr)
                self.assertEqual(res.returncode, 0, f"{args}: {res.stderr}")
                self.assertNotIn("Her şey yolunda", res.stdout)
                self.assertNotIn("Otomatik kontrol", res.stdout)
                self.assertNotIn("Eşitleme tamam", res.stdout)
                self.assertNotIn("karakter", res.stdout)
            doc_verbose = _run([sys.executable, "-B", str(vault / "vesper.py"), "--human", "doctor", "--verbose"], cwd=vault, env=env_tr)
            self.assertIn("Vesper ", doc_verbose.stdout)
            self.assertNotIn("\nBeyin ", "\n" + doc_verbose.stdout)

            # Standalone Vesper rejects --update-notifications on
            un = _run([sys.executable, "-B", str(vault / "vesper.py"), "preferences", "--update-notifications", "on"], cwd=vault, env=env_en)
            self.assertEqual(un.returncode, 1)
            self.assertIn("disabled in standalone Vesper", un.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_no_ui_language_switching_in_code(self) -> None:
        forbidden = ("VESPER_LANG", "detect_lang")
        offenders: list[str] = []
        for d in ("vesper", "search"):
            for path in sorted((REPO_ROOT / d).rglob("*.py")):
                text = path.read_text(encoding="utf-8")
                matched = [tok for tok in forbidden if tok in text]
                if matched:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}: {matched}")
        self.assertEqual(offenders, [], f"UI language switching leftovers found: {offenders}")

    def test_no_legacy_beyin_internal_tokens(self) -> None:
        tokens = (
            ".beyin-",
            "BEYIN_V3_",
            "<!-- beyin-",
            "beyin-v3",
            "beyin-doktor",
            "beyin-guncelle",
        )
        targets: list[Path] = [REPO_ROOT / "install.py"]
        for d in ("vesper", "search", "skills", "tests"):
            root = REPO_ROOT / d
            if root.is_dir():
                for ext in ("*.py", "*.md", "*.command"):
                    targets.extend(sorted(root.rglob(ext)))
        offenders: list[str] = []
        this_file = Path(__file__).resolve()
        for path in targets:
            if path.resolve() == this_file:
                continue
            text = path.read_text(encoding="utf-8")
            matched = [tok for tok in tokens if tok in text]
            if matched:
                offenders.append(f"{path.relative_to(REPO_ROOT)}: {matched}")
        self.assertEqual(offenders, [], f"legacy beyin tokens found: {offenders}")

    def test_no_purged_legacy_loaders_or_unsupported_harnesses(self) -> None:
        tokens = (
            "beyin/import_guard.py",
            "beyin_v3_launchers.py",
            "BEYIN_JEV_DISABLE",
            "PI_SESSION_ID",
            "hermes_without_terminal",
            "global_opencode_plugin_path",
            "OPENCODE_PLUGIN",
            "v2-migration.json",
            "beyin_hint",
            "beyin_settings_file",
        )
        offenders: list[str] = []
        for path in sorted((REPO_ROOT / "vesper").rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            matched = [tok for tok in tokens if tok in text]
            if matched:
                offenders.append(f"{path.relative_to(REPO_ROOT)}: {matched}")
        self.assertEqual(offenders, [], f"purged legacy tokens found in vesper/: {offenders}")

    def test_en_cli_outputs_have_no_turkish_leaks(self) -> None:
        turkish_leaks = ("karakter", "Otomatik kontrol", "Bakmanız gereken", "Her şey yolunda")
        tmp = Path(tempfile.mkdtemp(prefix="vesper-test-en-cli-"))
        try:
            home = tmp / "home"
            (home / "tmp").mkdir(parents=True)
            vault = tmp / "vault"
            state = tmp / "state"
            vault.mkdir()
            env_en = _clean_env(home)
            self.assertEqual(
                _run([sys.executable, "-B", str(INSTALL), "--vault", str(vault), "--state", str(state)], cwd=REPO_ROOT, env=env_en).returncode,
                0,
            )
            commands = (
                ["--human", "preferences"],
                ["--human", "doctor", "--verbose"],
                ["--human", "companion-compact", "--dry-run"],
            )
            for args in commands:
                res = _run([sys.executable, "-B", str(vault / "vesper.py"), *args], cwd=vault, env=env_en)
                self.assertEqual(res.returncode, 0, f"{args}: {res.stderr}")
                combined = res.stdout + "\n" + res.stderr
                for leak in turkish_leaks:
                    self.assertNotIn(leak, combined, f"Turkish leak {leak!r} in {args}: {combined}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_skill_slicers_on_english_skills(self) -> None:
        sys.path.insert(0, str(REPO_ROOT))
        from vesper.install import without_companion_audit, without_identity_protocol

        vesper_skill = (REPO_ROOT / "skills" / "vesper.md").read_text(encoding="utf-8")
        sliced_vesper = without_identity_protocol(vesper_skill)
        self.assertNotEqual(sliced_vesper, vesper_skill, "without_identity_protocol did not modify skills/vesper.md")
        self.assertLess(len(sliced_vesper), len(vesper_skill))
        self.assertIn("---", sliced_vesper)

        audit_skill = (REPO_ROOT / "skills" / "vesper-audit.md").read_text(encoding="utf-8")
        sliced_audit = without_companion_audit(audit_skill)
        self.assertNotEqual(sliced_audit, audit_skill, "without_companion_audit did not modify skills/vesper-audit.md")
        self.assertLess(len(sliced_audit), len(audit_skill))
        self.assertIn("---", sliced_audit)


if __name__ == "__main__":
    unittest.main()
