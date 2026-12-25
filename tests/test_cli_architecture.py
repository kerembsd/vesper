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

    def test_doctor_pending_events_guidance_matches_real_queue(self) -> None:
        from vesper.hook_impl import enqueue_event

        with tempfile.TemporaryDirectory(prefix="vesper-doctor-queue-") as tmp:
            root = Path(tmp).resolve()
            home, vault, state = root / "home", root / "vault", root / "state"
            (home / "tmp").mkdir(parents=True)
            vault.mkdir()
            env = _clean_env(home)
            install = _run([sys.executable, "-B", str(INSTALL), "--vault", str(vault), "--state", str(state)], cwd=REPO_ROOT, env=env)
            self.assertEqual(install.returncode, 0, install.stderr)
            key = enqueue_event(vault, state, {"hook_event_name": "UserPromptSubmit", "session_id": "doctor-test", "prompt": "Check queue"}, "antigravity")
            pending = state / "hook-queue" / (key + ".json")
            self.assertTrue(pending.is_file())
            cli = [sys.executable, "-B", str(vault / "vesper.py")]
            for args in (["--human", "doctor"], ["--human", "doctor", "--verbose"]):
                report = _run(cli + args, cwd=vault, env=env)
                self.assertEqual(report.returncode, 0, report.stderr)
                self.assertIn("Stop hook", report.stdout)
                self.assertNotIn("vesper.py sync", report.stdout)
                self.assertTrue(pending.is_file())
            synced = _run(cli + ["sync", "--json"], cwd=vault, env=env)
            self.assertEqual(synced.returncode, 0, synced.stderr)
            self.assertTrue(pending.is_file(), "Regular source sync must not process session events")
            drained = _run([sys.executable, "-B", str(vault / ".claude" / "scripts" / "vesper_hook.py"), "--vault", str(vault), "--state", str(state), "--harness", "antigravity", "--drain-queue"], cwd=vault, env=env)
            self.assertEqual(drained.returncode, 0, drained.stderr)
            self.assertFalse(pending.exists())
            report = _run(cli + ["doctor", "--json"], cwd=vault, env=env)
            self.assertEqual(report.returncode, 0, report.stderr)
            self.assertEqual(json.loads(report.stdout)["pending_events"], 0)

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

            # health alias must not rewrite option values like `--project health`
            opt = _run([sys.executable, "-B", str(vault / "vesper.py"), "health", "--project", "health"], cwd=vault, env=env_en)
            self.assertNotIn("--project doctor", opt.stderr)

            # Compact doctor card stays English even under Turkish locale + VESPER_LANG=tr
            doc_en = _run([sys.executable, "-B", str(vault / "vesper.py"), "--human", "health"], cwd=vault, env=env_en)
            doc_tr = _run([sys.executable, "-B", str(vault / "vesper.py"), "--human", "health"], cwd=vault, env=env_tr)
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

            # Standalone Vesper no longer accepts --update-notifications
            un = _run([sys.executable, "-B", str(vault / "vesper.py"), "preferences", "--update-notifications", "on"], cwd=vault, env=env_en)
            self.assertNotEqual(un.returncode, 0)
            self.assertIn("unrecognized arguments: --update-notifications", un.stderr)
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

    def test_vesper_skill_reference_install_exclude_and_uninstall(self) -> None:
        sys.path.insert(0, str(REPO_ROOT))
        import json
        from vesper import install as installer

        tmp = Path(tempfile.mkdtemp(prefix="vesper-skill-ref-"))
        try:
            vault = tmp / "vault"
            state = tmp / "state"
            vault.mkdir()
            state.mkdir()

            installer.install(vault, state, version="1.0.0")
            for root in (".agents", ".claude"):
                self.assertTrue((vault / root / "skills" / "vesper" / "SKILL.md").is_file())
                self.assertTrue((vault / root / "skills" / "vesper" / "reference.md").is_file())
                self.assertEqual(
                    (vault / root / "skills" / "vesper" / "reference.md").read_bytes(),
                    (REPO_ROOT / "skills" / "vesper-reference.md").read_bytes(),
                )

            installer.install(vault, state, uninstall=True)
            for root in (".agents", ".claude"):
                self.assertFalse((vault / root / "skills" / "vesper" / "SKILL.md").exists())
                self.assertFalse((vault / root / "skills" / "vesper" / "reference.md").exists())

            (vault / ".vesper-exclusions.json").write_text(
                json.dumps({"excluded_components": ["skills/vesper"]}), encoding="utf-8"
            )
            installer.install(vault, state, version="1.0.0")
            for root in (".agents", ".claude"):
                self.assertFalse((vault / root / "skills" / "vesper" / "SKILL.md").exists())
                self.assertFalse((vault / root / "skills" / "vesper" / "reference.md").exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_vesper_marker_renames_and_english_notices(self) -> None:
        sys.path.insert(0, str(REPO_ROOT))
        import importlib.util
        import json
        from vesper import audit, bridge, compact, hygiene, install as installer, parallel

        # 1. compact._checkpoint_ranges recognizes vesper-checkpoint: cards and respects fences/ownership
        owner1 = "1" * 64
        owner2 = "2" * 64
        nonce = "3" * 64
        lines = [
            "## History\n",
            f"## 2026-12-25 02:00 · Test card · aabbccdd <!-- vesper-checkpoint:{owner1}:{nonce} -->\n",
            "body line\n",
            "```md\n",
            f"<!-- /vesper-checkpoint:{owner1} -->\n",
            "```\n",
            f"<!-- /vesper-checkpoint:{owner1} -->\n",
        ]
        ranges = compact._checkpoint_ranges(lines, 0)
        self.assertEqual(ranges, {1: (6, "aabbccdd", owner1)})
        # A mismatched end marker does not pair with the opening card
        mismatched = list(lines[:-1]) + [f"<!-- /vesper-checkpoint:{owner2} -->\n"]
        self.assertEqual(compact._checkpoint_ranges(mismatched, 0), {})

        # 2. parallel._ago is English-only
        self.assertEqual(parallel._ago(10), "just now")
        self.assertEqual(parallel._ago(180), "3m ago")

        # 3. hygiene.hook_cap_warning ignores unsupported 'pi' and emits English for handoff files
        tmp = Path(tempfile.mkdtemp(prefix="vesper-test-markers-"))
        try:
            vault = tmp / "vault"
            state = tmp / "state"
            home = tmp / "home"
            (vault / "projects" / "demo").mkdir(parents=True)
            (home / "tmp").mkdir(parents=True)
            threads = vault / "projects" / "demo" / "Threads.md"
            threads.write_text("word " * 600, encoding="utf-8")
            payload = {"hook_event_name": "PostToolUse", "tool_input": {"file_path": str(threads)}}
            self.assertEqual(hygiene.hook_cap_warning(vault, payload, cap=500, harness="pi", state=state), "")
            warn = hygiene.hook_cap_warning(vault, payload, cap=500, harness="claude", state=state)
            self.assertIn("Large handoff file:", warn)
            self.assertNotIn("Buyuk devir", warn)

            # 4. hygiene.folder_questions emits English
            (vault / "research").mkdir()
            questions = hygiene.folder_questions(vault, state, cooldown_days=0)
            if questions:
                self.assertIn("Folder ", questions[0])
                self.assertIn("days.", questions[0])
                self.assertNotIn("klasoru", questions[0])

            # 5. audit._evaluate_pair produces English recommendations
            a = {
                "path": "a.md", "title": "Alpha", "tokens": {"alpha", "beta", "gamma", "delta", "epsilon", "zeta"},
                "words_count": 100, "updated_ts": 1000.0, "status": "active", "headings": set(), "front": {}, "body": "active alpha beta gamma delta epsilon zeta", "links": set(), "supersedes": [],
            }
            b = {
                "path": "b.md", "title": "Alpha", "tokens": {"alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta"},
                "words_count": 100, "updated_ts": 2000.0, "status": "active", "headings": set(), "front": {}, "body": "active alpha beta gamma delta epsilon zeta eta", "links": set(), "supersedes": [],
            }
            finding = audit._evaluate_pair(a, b, threshold=0.5, min_shared=4)
            self.assertIsNotNone(finding)
            for tr in ("ortusuyor", "degismis", "baglam yukunu", "degerlendir"):
                self.assertNotIn(tr, finding["recommendation"])

            # 6. entry._vault_root resolves installed .claude/scripts/vesper/entry.py
            env = _clean_env(home)
            self.assertEqual(
                _run([sys.executable, "-B", str(INSTALL), "--vault", str(vault), "--state", str(state)], cwd=REPO_ROOT, env=env).returncode,
                0,
            )
            spec = importlib.util.spec_from_file_location("vesper_installed_entry_test", vault / ".claude" / "scripts" / "vesper" / "entry.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self.assertEqual(mod._vault_root(), vault.resolve())

            # 7. Invalid JSON configs report English-only notices under tr_TR locale
            for cfg in ("hygiene.json", "context-fill.json", "context-dedupe.json", "context-share.json"):
                (state / cfg).write_text("{bad json", encoding="utf-8")
            env_tr = dict(env, LANG="tr_TR.UTF-8", LC_ALL="tr_TR.UTF-8")
            res = _run([sys.executable, "-B", str(vault / "vesper.py"), "preferences", "--json"], cwd=vault, env=env_tr)
            self.assertEqual(res.returncode, 0, res.stderr)
            prefs = json.loads(res.stdout)
            for key in ("hygiene_notice", "context_fill_notice", "context_dedupe_notice", "context_share_notice"):
                self.assertIn("is invalid", prefs[key])
                self.assertNotIn("gecersiz", prefs[key])

            # 8. bridge.GEMINI_BLOCK recognizes only new vesper-bridge
            new_block = bridge.gemini_md_content()
            self.assertIn("<!-- vesper-bridge:start -->", new_block)
            self.assertIsNotNone(bridge.GEMINI_BLOCK.search(new_block))
            old_block = new_block.replace("vesper-bridge", "vesper-v3-bridge")
            self.assertIsNone(bridge.GEMINI_BLOCK.search(old_block))

            # 9. Interrupted install recovery succeeds without ROOT / 'beyin'
            journal = {
                "schema": 1, "vault": str(vault.resolve()), "direction": "update",
                "from_version": "1.0.0", "to_version": "1.0.0", "operations": [],
            }
            (vault_state := state / "install-journal.json").write_text(json.dumps(journal), encoding="utf-8")
            recovered = installer.install(vault, state)
            self.assertTrue(recovered.get("install_resumed"))
            self.assertFalse(vault_state.exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_no_final_purge_regressions(self) -> None:
        forbidden = (
            "beyin-checkpoint:",
            "beyin-field:",
            "beyin-homepage-create:",
            "prefix = 'beyin-note-'",
            "LEGACY_HOOK_FILES",
            "LEGACY_RUNNERS",
            "RETIRED_STUB",
            "has_yakala",
            "update-notifications",
            "update_notifications",
            "legacy_external_schedules",
            "update_conflict_text",
            "beyin_runner",
            "encoded_beyin_hook",
            "_beyin_handler",
            "kept_legacy",
            "V2_WINDOW_NOTE",
            "without_v2_window",
            "_LEGACY_LATEST_RULES",
            "vesper-v3-bridge",
            "_GEMINI_LEGACY_LINE",
            "released_format",
            ".v3-backup-",
            ".v3-skill-",
            "Last-Session/Threads",
            "v3-install.json",
            "kapi.json",
            "kapi-kur.json",
            "kapi.lock",
            "KapiError",
            "last-update.json",
            "update-journal.json",
            "update-lock.sqlite3",
            "v2-bodydf",
            "kasa-class",
            "kasa_excluded",
            "ingest-server",
            "_LEGACY_EXTERNAL_REASON_PREFIX",
            "_LEGACY_RELINK",
            "soruldu",
            "Soru sirasi",
            "Kapı",
            "check_instruction_conflicts",
            "claude_import_paths",
            "legacy_roots_covering",
            ".vesper-update-",
        )
        offenders: list[str] = []
        for path in sorted((REPO_ROOT / "vesper").rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            matched = [tok for tok in forbidden if tok in text]
            if matched:
                offenders.append(f"{path.relative_to(REPO_ROOT)}: {matched}")
        self.assertEqual(offenders, [], f"final purge regressions found in vesper/: {offenders}")


if __name__ == "__main__":
    unittest.main()
