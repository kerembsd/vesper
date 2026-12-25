"""Focused CLI tests for --note-language preference, context language hints, and --also."""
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


def _clean_env(home: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CLAUDE_", "CODEX_", "ANTIGRAVITY_", "GEMINI_", "VESPER_"))
    }
    tmp_dir = home / "tmp"
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["XDG_STATE_HOME"] = str(home / ".local" / "state")
    env["TMPDIR"] = str(tmp_dir)
    env["TEMP"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["NO_COLOR"] = "1"
    return env


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
    )


class CliLanguageHintTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vesper-test-lang-hint-"))
        self.home = self.tmp / "home"
        (self.home / "tmp").mkdir(parents=True)
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        self.vault.mkdir()
        self.env = _clean_env(self.home)
        inst = _run(
            [sys.executable, "-B", str(INSTALL), "--vault", str(self.vault), "--state", str(self.state)],
            cwd=REPO_ROOT,
            env=self.env,
        )
        self.assertEqual(inst.returncode, 0, inst.stderr or inst.stdout)
        (self.vault / "knowledge").mkdir(exist_ok=True)
        (self.vault / "knowledge" / "veritabani-yedekleme.md").write_text(
            "---\ntitle: Veritabani Yedekleme\nvisibility: internal\n---\n"
            "# Veritabani Yedekleme\n\n"
            "Sunucu kurulumu ve yedekleme adimlari: veritabani sifreleme kontrolu.\n",
            encoding="utf-8",
        )
        sync = _run([sys.executable, "-B", str(self.vault / "vesper.py"), "sync"], cwd=self.vault, env=self.env)
        self.assertEqual(sync.returncode, 0, sync.stderr or sync.stdout)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _vesper(self, *args: str) -> subprocess.CompletedProcess[str]:
        return _run([sys.executable, "-B", str(self.vault / "vesper.py"), *args], cwd=self.vault, env=self.env)

    def test_note_language_preference_set_validate_display_and_clear(self) -> None:
        initial = self._vesper("preferences", "--json")
        self.assertEqual(initial.returncode, 0, initial.stderr)
        self.assertEqual(json.loads(initial.stdout)["note_language"], "")

        saved = self._vesper("preferences", "--note-language", "pt-BR", "--json")
        self.assertEqual(saved.returncode, 0, saved.stderr)
        payload = json.loads(saved.stdout)
        self.assertEqual(payload["status"], "saved")
        self.assertEqual(payload["note_language"], "pt-BR")
        self.assertEqual(
            json.loads((self.vault / ".vesper-note-language.json").read_text(encoding="utf-8")),
            "pt-BR",
        )

        human = self._vesper("--human", "preferences")
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn("Note language: pt-BR", human.stdout)

        invalid = self._vesper("preferences", "--note-language", "123 bad!", "--json")
        self.assertNotEqual(invalid.returncode, 0)
        self.assertEqual(
            json.loads((self.vault / ".vesper-note-language.json").read_text(encoding="utf-8")),
            "pt-BR",
        )

        cleared = self._vesper("preferences", "--note-language", "", "--json")
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertEqual(json.loads(cleared.stdout)["note_language"], "")

        human_cleared = self._vesper("--human", "preferences")
        self.assertEqual(human_cleared.returncode, 0, human_cleared.stderr)
        self.assertNotIn("Note language:", human_cleared.stdout)

    def test_empty_context_emits_language_hint_and_also_retries_manually(self) -> None:
        # Without --note-language configured, an empty lookup abstains with no language hint.
        no_lang = self._vesper("context", "--harness", "claude", "--no-sync", "database encryption backup", "--json")
        self.assertEqual(no_lang.returncode, 0, no_lang.stderr)
        no_lang_data = json.loads(no_lang.stdout)
        self.assertTrue(no_lang_data["abstained"])
        self.assertEqual(no_lang_data["records"], [])
        self.assertNotIn("hint", no_lang_data)

        # Configure note language: empty lookup does not auto-translate/retry; it returns a hint.
        cfg = self._vesper("preferences", "--note-language", "tr", "--json")
        self.assertEqual(cfg.returncode, 0, cfg.stderr)

        with_lang = self._vesper("context", "--harness", "claude", "--no-sync", "database encryption backup", "--json")
        self.assertEqual(with_lang.returncode, 0, with_lang.stderr)
        with_lang_data = json.loads(with_lang.stdout)
        self.assertTrue(with_lang_data["abstained"])
        self.assertEqual(with_lang_data["records"], [])
        self.assertIn("hint", with_lang_data)
        self.assertIn("The configured note language is tr.", with_lang_data["hint"])
        self.assertIn("--also", with_lang_data["hint"])

        # Human output surfaces the same hint on an empty context lookup.
        human_empty = self._vesper("--human", "context", "--harness", "claude", "--no-sync", "database encryption backup")
        self.assertEqual(human_empty.returncode, 0, human_empty.stderr)
        self.assertIn("No matching sources found.", human_empty.stdout)
        self.assertIn("The configured note language is tr.", human_empty.stdout)
        self.assertIn("--also", human_empty.stdout)

        # Direct match in the note language returns records without emitting a language hint.
        direct = self._vesper("context", "--harness", "claude", "--no-sync", "veritabani sifreleme", "--json")
        self.assertEqual(direct.returncode, 0, direct.stderr)
        direct_data = json.loads(direct.stdout)
        self.assertFalse(direct_data["abstained"])
        self.assertTrue(any(r["source"] == "knowledge/veritabani-yedekleme.md" for r in direct_data["records"]))
        self.assertNotIn("hint", direct_data)

        # Retrying with --also using translated subject words finds the note and omits the hint.
        retried = self._vesper(
            "context", "--harness", "claude", "--no-sync",
            "database encryption backup",
            "--also", "veritabani sifreleme yedekleme",
            "--json",
        )
        self.assertEqual(retried.returncode, 0, retried.stderr)
        retried_data = json.loads(retried.stdout)
        self.assertFalse(retried_data["abstained"])
        self.assertTrue(any(r["source"] == "knowledge/veritabani-yedekleme.md" for r in retried_data["records"]))
        self.assertNotIn("hint", retried_data)

        # When --also is already provided and still empty, the hint is not repeated.
        still_empty = self._vesper(
            "context", "--harness", "claude", "--no-sync",
            "unmatched alpha query",
            "--also", "eslesmeyen beta sorgusu",
            "--json",
        )
        self.assertEqual(still_empty.returncode, 0, still_empty.stderr)
        still_empty_data = json.loads(still_empty.stdout)
        self.assertTrue(still_empty_data["abstained"])
        self.assertNotIn("hint", still_empty_data)

        # Clearing --note-language removes the hint again.
        clear = self._vesper("preferences", "--note-language", "", "--json")
        self.assertEqual(clear.returncode, 0, clear.stderr)
        after_clear = self._vesper("context", "--harness", "claude", "--no-sync", "database encryption backup", "--json")
        self.assertEqual(after_clear.returncode, 0, after_clear.stderr)
        self.assertNotIn("hint", json.loads(after_clear.stdout))

    def test_also_rejects_empty_and_multiple_alternate_queries(self) -> None:
        empty_also = self._vesper(
            "context", "--harness", "claude", "--no-sync",
            "database encryption", "--also", "   ", "--json",
        )
        self.assertNotEqual(empty_also.returncode, 0)
        self.assertIn("--also accepts one nonempty alternate query", empty_also.stdout + empty_also.stderr)

        multi_also = self._vesper(
            "context", "--harness", "claude", "--no-sync",
            "database encryption", "--also", "veritabani", "--also", "yedekleme", "--json",
        )
        self.assertNotEqual(multi_also.returncode, 0)
        self.assertIn("--also accepts one nonempty alternate query", multi_also.stdout + multi_also.stderr)


if __name__ == "__main__":
    unittest.main()
