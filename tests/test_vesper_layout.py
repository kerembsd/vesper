"""Regression tests for Vesper flat knowledge/daily layout and branding."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL = REPO_ROOT / "install.py"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _clean_env(home: Path) -> dict[str, str]:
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
    return env


def _run(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        input=stdin,
        text=True,
        capture_output=True,
        timeout=30,
    )


class VesperLayoutTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vesper-test-layout-"))
        self.home = self.tmp / "home"
        (self.home / "tmp").mkdir(parents=True)
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        self.vault.mkdir()
        self.env = _clean_env(self.home)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _install(self) -> None:
        res = _run(
            [sys.executable, "-B", str(INSTALL), "--vault", str(self.vault), "--state", str(self.state)],
            cwd=REPO_ROOT,
            env=self.env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_default_daily_layout_is_flat(self) -> None:
        from vesper.preferences import read_daily_layout

        self.assertEqual(read_daily_layout(self.vault), "flat")

    def test_receipt_projection_uses_flat_knowledge_and_daily(self) -> None:
        self._install()
        res = _run(
            [
                sys.executable, "-B", str(self.vault / "vesper.py"),
                "receipt", "--harness", "claude",
                "--event-id", "test-flat-layout",
                "--summary", "Flat layout smoke test.\nLearned: none (test).",
                "--ref", "memory/Core.md",
            ],
            cwd=self.vault,
            env=self.env,
        )
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

        outcomes = self.vault / "knowledge" / "outcomes.md"
        self.assertTrue(outcomes.is_file(), "expected knowledge/outcomes.md")
        self.assertIn("Flat layout smoke test.", outcomes.read_text(encoding="utf-8"))
        self.assertFalse((self.vault / "knowledge" / "v3").exists())
        self.assertFalse((self.vault / "daily" / "v3").exists())

        daily_files = sorted((self.vault / "daily").glob("*.md"))
        self.assertEqual(len(daily_files), 1, f"expected one flat daily file, got {daily_files}")
        self.assertIn("Flat layout smoke test.", daily_files[0].read_text(encoding="utf-8"))

    def test_human_daily_note_is_preserved(self) -> None:
        self._install()
        # Write a receipt first to discover the local YYYY-MM-DD filename.
        from datetime import datetime

        today = datetime.now().astimezone().strftime("%Y-%m-%d")
        human_daily = self.vault / "daily" / f"{today}.md"
        human_daily.parent.mkdir(parents=True, exist_ok=True)
        human_text = "# My Personal Day\n\nHuman-authored note.\n"
        human_daily.write_text(human_text, encoding="utf-8")

        res = _run(
            [
                sys.executable, "-B", str(self.vault / "vesper.py"),
                "receipt", "--harness", "claude",
                "--event-id", "test-preserve-daily",
                "--summary", "Should not overwrite human daily.\nLearned: none (test).",
                "--ref", "memory/Core.md",
            ],
            cwd=self.vault,
            env=self.env,
        )
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
        self.assertEqual(human_daily.read_text(encoding="utf-8"), human_text)
        self.assertTrue((self.vault / "knowledge" / "outcomes.md").is_file())
        self.assertFalse((self.vault / "knowledge" / "v3").exists())
        self.assertFalse((self.vault / "daily" / "v3").exists())

    def test_session_start_uses_vesper_context_header(self) -> None:
        self._install()
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "layout-check-session", "source": "startup"})
        res = _run(
            [
                sys.executable, "-B",
                str(self.vault / ".claude" / "scripts" / "vesper_hook.py"),
                "--vault", str(self.vault),
                "--state", str(self.state),
                "--harness", "claude",
            ],
            cwd=self.vault,
            env=self.env,
            stdin=payload,
        )
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
        self.assertIn("Vesper source-backed context", res.stdout)
        self.assertNotIn("V3 source-backed context", res.stdout)

    def test_note_create_rejects_managed_outcomes_path(self) -> None:
        self._install()
        req = json.dumps({"source": "knowledge/outcomes.md", "text": "# Overwrite attempt\n"})
        res = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "note-create", "--json"],
            cwd=self.vault,
            env=self.env,
            stdin=req,
        )
        self.assertNotEqual(res.returncode, 0)
        combined = res.stdout + res.stderr
        self.assertIn("Vesper", combined)
        self.assertNotIn("V3 command", combined)

    def test_daily_layout_rejects_v3_and_accepts_flat_or_off(self) -> None:
        from vesper.preferences import read_daily_layout, save_daily_layout

        self._install()
        with self.assertRaises(ValueError):
            save_daily_layout(self.vault, "v3")
        bad = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "preferences", "--daily-layout", "v3"],
            cwd=self.vault,
            env=self.env,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(save_daily_layout(self.vault, "off"), "off")
        self.assertEqual(read_daily_layout(self.vault), "off")
        self.assertEqual(save_daily_layout(self.vault, "flat"), "flat")
        self.assertEqual(read_daily_layout(self.vault), "flat")

    def test_fresh_install_uses_vesper_manifest_and_version(self) -> None:
        self._install()
        manifest_path = self.state / "vesper-install.json"
        legacy_path = self.state / "v3-install.json"
        self.assertTrue(manifest_path.is_file(), "expected vesper-install.json")
        self.assertFalse(legacy_path.exists(), "did not expect v3-install.json on fresh install")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("version"), "1.0.0")

    def test_legacy_manifest_migrates_atomically_on_reinstall(self) -> None:
        self._install()
        manifest_path = self.state / "vesper-install.json"
        legacy_path = self.state / "v3-install.json"
        manifest_path.rename(legacy_path)
        self.assertFalse(manifest_path.exists())
        self.assertTrue(legacy_path.is_file())

        doc = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "doctor", "--json"],
            cwd=self.vault,
            env=self.env,
        )
        self.assertEqual(doc.returncode, 0, doc.stderr or doc.stdout)
        doc_json = json.loads(doc.stdout)
        self.assertTrue(doc_json["state_location"]["installed_at_effective_state"])

        self._install()
        self.assertTrue(manifest_path.is_file(), "expected migrated vesper-install.json")
        self.assertFalse(legacy_path.exists(), "expected legacy v3-install.json to be removed after migration")

        uninst = _run(
            [sys.executable, "-B", str(INSTALL), "--vault", str(self.vault), "--state", str(self.state), "--uninstall"],
            cwd=REPO_ROOT,
            env=self.env,
        )
        self.assertEqual(uninst.returncode, 0, uninst.stderr or uninst.stdout)
        self.assertFalse(manifest_path.exists())
        self.assertFalse(legacy_path.exists())

    def test_soul_md_removed_from_identity_but_user_file_preserved(self) -> None:
        from vesper import companion, companion_meta

        self.assertEqual(companion.IDENTITY, {"Core.md"})
        self.assertNotIn("Soul.md", companion_meta.NAMES)

        soul = self.vault / "memory" / "Soul.md"
        soul.parent.mkdir(parents=True, exist_ok=True)
        soul_text = "# Personal Soul Note\n\nKeep me untouched.\n"
        soul.write_text(soul_text, encoding="utf-8")

        self._install()
        sync_res = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "sync"],
            cwd=self.vault,
            env=self.env,
        )
        self.assertEqual(sync_res.returncode, 0, sync_res.stderr or sync_res.stdout)
        self.assertEqual(soul.read_text(encoding="utf-8"), soul_text)


if __name__ == "__main__":
    unittest.main()
