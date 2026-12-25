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

    def test_fresh_install_uses_vesper_manifest_and_install_state_files(self) -> None:
        self._install()
        manifest_path = self.state / "vesper-install.json"
        self.assertTrue(manifest_path.is_file(), "expected vesper-install.json")
        self.assertTrue((self.state / "install-lock.sqlite3").is_file(), "expected install-lock.sqlite3")
        self.assertTrue((self.state / "last-install.json").is_file(), "expected last-install.json")
        for legacy in ("v3-install.json", "update-lock.sqlite3", "last-update.json", "update-journal.json"):
            self.assertFalse((self.state / legacy).exists(), f"did not expect {legacy}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("version"), (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip())

    def test_learn_review_json_and_human_outputs_succeed(self) -> None:
        self._install()
        _run([sys.executable, "-B", str(self.vault / "vesper.py"), "sync"], cwd=self.vault, env=self.env)
        js = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "learn", "--review", "--json"],
            cwd=self.vault,
            env=self.env,
        )
        self.assertEqual(js.returncode, 0, js.stderr or js.stdout)
        data = json.loads(js.stdout)
        self.assertEqual(data.get("status"), "ok")

        hum = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "--human", "learn", "--review"],
            cwd=self.vault,
            env=self.env,
        )
        self.assertEqual(hum.returncode, 0, hum.stderr or hum.stdout)
        self.assertIn("Learning review:", hum.stdout)
        self.assertNotIn("learning_review_line", hum.stdout + hum.stderr)

    def test_gate_uses_english_state_files_and_cli_rejects_turkish_aliases(self) -> None:
        self._install()
        (self.home / ".claude").mkdir(parents=True, exist_ok=True)
        setup = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "gate", "setup", "--client", "claude", "--json"],
            cwd=self.vault,
            env=self.env,
        )
        self.assertEqual(setup.returncode, 0, setup.stderr or setup.stdout)
        self.assertTrue((self.state / "gate-install.json").is_file(), "expected gate-install.json")
        self.assertTrue((self.state / "gate.lock").is_file(), "expected gate.lock")
        for legacy in ("kapi.json", "kapi-kur.json", "kapi.lock"):
            self.assertFalse((self.state / legacy).exists(), f"did not expect {legacy}")

        for alias in ("saglik", "ara", "bagla", "durum", "kapi"):
            res = _run(
                [sys.executable, "-B", str(self.vault / "vesper.py"), alias],
                cwd=self.vault,
                env=self.env,
            )
            self.assertNotEqual(res.returncode, 0, f"expected Turkish alias '{alias}' to be rejected")

    def test_optout_marker_protects_session_without_legacy_done_pair(self) -> None:
        from vesper.hook_common import reminder_opt_out

        folder = self.state / "receipt-reminders"
        folder.mkdir(parents=True, exist_ok=True)
        digest = "a" * 64
        # Empty .done/.kdone pair is no longer treated as an opt-out
        (folder / (digest + ".done")).write_bytes(b"")
        (folder / (digest + ".kdone")).write_bytes(b"")
        self.assertFalse(reminder_opt_out(folder, digest))
        # Explicit .optout marker is respected
        (folder / (digest + ".optout")).write_bytes(b"")
        self.assertTrue(reminder_opt_out(folder, digest))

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

    def test_folder_question_markers_doctor_and_gate_roots(self) -> None:
        import os
        import time
        from vesper import gate, hygiene

        quiet_dir = self.vault / "Reading"
        quiet_dir.mkdir(parents=True, exist_ok=True)
        old_ts = time.time() - (60 * 86400)
        os.utime(quiet_dir, (old_ts, old_ts))

        questions = hygiene.folder_questions(self.vault, self.state, cooldown_days=30)
        self.assertEqual(len(questions), 1)
        self.assertTrue((self.state / "folder-question-markers" / "Reading.stamp").is_file())
        self.assertFalse((self.state / "soruldu").exists())

        self._install()
        doctor = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "doctor", "--json"],
            cwd=self.vault,
            env=self.env,
        )
        self.assertEqual(doctor.returncode, 0, doctor.stderr or doctor.stdout)
        doctor_data = json.loads(doctor.stdout)
        self.assertNotIn("instruction_conflicts", doctor_data)

        found, checked = gate.bridge_roots_covering(self.state, str(self.vault))
        self.assertIsInstance(found, list)
        self.assertIsInstance(checked, list)
        self.assertFalse(hasattr(gate, "legacy_roots_covering"))


if __name__ == "__main__":
    unittest.main()
