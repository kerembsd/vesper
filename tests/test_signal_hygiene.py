"""Unit and integration tests for Intentional Memory & Signal Hygiene."""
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


def _rules_doc(global_n: int, scoped_n: int = 0) -> str:
    lines = ["# Rules", ""]
    for i in range(1, global_n + 1):
        lines.append(f"- 2026-12-24: Global rule {i}.")
    for j in range(1, scoped_n + 1):
        tag = f"[scope: proj{j}]" if j % 2 else f"[kapsam: proj{j}]"
        lines.append(f"- {tag} See projects/proj{j}/Rules.md.")
    return "\n".join(lines) + "\n"


class SignalHygieneTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vesper-test-hygiene-"))
        self.home = self.tmp / "home"
        (self.home / "tmp").mkdir(parents=True)
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        self.vault.mkdir()
        self.env_en = _clean_env(self.home)
        self.env_tr = _clean_env(self.home, tr_locale=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _install(self) -> None:
        res = _run(
            [sys.executable, "-B", str(INSTALL), "--vault", str(self.vault), "--state", str(self.state)],
            cwd=REPO_ROOT,
            env=self.env_en,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    def _note_read(self, source: str) -> dict:
        res = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "note-read", source],
            cwd=self.vault,
            env=self.env_en,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def _note_edit(self, payload: dict) -> dict:
        res = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "note-edit", "--file", "-"],
            cwd=self.vault,
            env=self.env_en,
            stdin=json.dumps(payload),
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def test_count_rules_semantics_and_starters(self) -> None:
        from vesper.companion_meta import (
            GLOBAL_RULE_SESSION_CAP,
            GLOBAL_RULE_SOFT_CAP,
            STARTERS,
            count_rules,
        )

        self.assertEqual(GLOBAL_RULE_SOFT_CAP, 8)
        self.assertEqual(GLOBAL_RULE_SESSION_CAP, 12)
        self.assertIn("## How I Think & Decide", STARTERS["Core.md"])
        self.assertIn("Rejection criteria", STARTERS["Core.md"])
        self.assertIn("Taste & voice anchors", STARTERS["Core.md"])
        self.assertIn("Known blind spots", STARTERS["Core.md"])
        self.assertIn("2-strike gate", STARTERS["Rules.md"])
        self.assertEqual(count_rules(STARTERS["Rules.md"]), {"global_rules": 0, "scoped_rules": 0, "total": 0})

        sample = (
            "---\n"
            "tags:\n"
            "  - ignored-frontmatter-item\n"
            "---\n"
            "# Rules\n\n"
            "- Global bullet one.\n"
            "* Global bullet two.\n"
            "1. Global numbered three [scope: global].\n"
            "+ Global four [kapsam: genel].\n"
            "- [scope: alpha] Project alpha pointer.\n"
            "- [kapsam: beta] Project beta pointer.\n"
            "- Multi-line rule with continuation scope.\n"
            "  Applies only in [scope: gamma].\n"
            "```markdown\n"
            "- Fenced example item must not count.\n"
            "```\n"
            "~~~\n"
            "- Tilde fenced item must not count.\n"
            "~~~\n"
        )
        self.assertEqual(
            count_rules(sample),
            {"global_rules": 4, "scoped_rules": 3, "total": 7},
        )

    def test_note_edit_rule_budget_global_vs_project_and_new_file(self) -> None:
        self._install()

        # Exactly 8 global + 3 scoped pointers -> no rule_budget warning
        initial = self._note_read("memory/Rules.md")
        res_8 = self._note_edit(
            {
                "source": "memory/Rules.md",
                "expected_sha256": initial["sha256"],
                "edits": [{"old": ("# Rules" + initial["content"].split("# Rules", 1)[1]), "new": _rules_doc(8, 3)}],
            }
        )
        self.assertEqual(res_8["status"], "written")
        self.assertNotIn("rule_budget", res_8)

        # Adding a 9th global rule succeeds (non-blocking) and attaches rule_budget warning
        res_9 = self._note_edit(
            {
                "source": "memory/Rules.md",
                "expected_sha256": res_8["sha256"],
                "edits": [
                    {
                        "old": "- 2026-12-24: Global rule 8.",
                        "new": "- 2026-12-24: Global rule 8.\n- 2026-12-24: Global rule 9.",
                    }
                ],
            }
        )
        self.assertEqual(res_9["status"], "written")
        self.assertIn("rule_budget", res_9)
        budget = res_9["rule_budget"]
        self.assertEqual(budget["global_rules"], 9)
        self.assertEqual(budget["cap"], 8)
        self.assertEqual(budget["scoped_pointers"], 3)
        self.assertIn("soft cap 8", budget["hint"])

        # Project-scoped Rules.md with 10 rules must NOT trigger the global soft-cap warning
        proj_create = self._note_edit(
            {
                "source": "projects/demo/Rules.md",
                "expected_sha256": None,
                "content": _rules_doc(10, 0),
            }
        )
        self.assertEqual(proj_create["status"], "written")
        self.assertNotIn("rule_budget", proj_create)

        proj_edit = self._note_edit(
            {
                "source": "projects/demo/Rules.md",
                "expected_sha256": proj_create["sha256"],
                "edits": [
                    {
                        "old": "- 2026-12-24: Global rule 10.",
                        "new": "- 2026-12-24: Global rule 10.\n- 2026-12-24: Global rule 11.",
                    }
                ],
            }
        )
        self.assertEqual(proj_edit["status"], "written")
        self.assertNotIn("rule_budget", proj_edit)

        # Creating memory/Rules.md fresh with 10 global rules also emits rule_budget
        (self.vault / "memory" / "Rules.md").unlink()
        fresh_10 = self._note_edit(
            {
                "source": "memory/Rules.md",
                "expected_sha256": None,
                "content": _rules_doc(10, 1),
            }
        )
        self.assertEqual(fresh_10["status"], "written")
        self.assertEqual(fresh_10["rule_budget"]["global_rules"], 10)
        self.assertEqual(fresh_10["rule_budget"]["scoped_pointers"], 1)

    def test_doctor_rules_budget_json_and_en_tr_cards(self) -> None:
        self._install()

        # At soft cap (8 global + 4 scoped): JSON carries counts, EN/TR doctor cards stay silent
        initial = self._note_read("memory/Rules.md")
        res_8 = self._note_edit(
            {
                "source": "memory/Rules.md",
                "expected_sha256": initial["sha256"],
                "edits": [{"old": ("# Rules" + initial["content"].split("# Rules", 1)[1]), "new": _rules_doc(8, 4)}],
            }
        )
        self.assertEqual(res_8["status"], "written")

        doc_json_8 = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "doctor", "--json"],
            cwd=self.vault,
            env=self.env_en,
        )
        self.assertEqual(doc_json_8.returncode, 0, doc_json_8.stderr)
        opening_8 = json.loads(doc_json_8.stdout)["companion_rules_opening"]
        self.assertEqual(opening_8["global_rules"], 8)
        self.assertEqual(opening_8["scoped_rules"], 4)
        self.assertEqual(opening_8["global_rule_cap"], 8)

        card_en_8 = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "--human", "doctor"],
            cwd=self.vault,
            env=self.env_en,
        )
        card_tr_8 = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "--human", "doctor"],
            cwd=self.vault,
            env=self.env_tr,
        )
        self.assertIn("All good", card_en_8.stdout)
        self.assertNotIn("Attention", card_en_8.stdout)
        self.assertIn("All good", card_tr_8.stdout)
        self.assertNotIn("Dikkat", card_tr_8.stdout)

        # Over soft cap (9 global + 4 scoped): single-line EN/TR Attention warning
        res_9 = self._note_edit(
            {
                "source": "memory/Rules.md",
                "expected_sha256": res_8["sha256"],
                "edits": [
                    {
                        "old": "- 2026-12-24: Global rule 8.",
                        "new": "- 2026-12-24: Global rule 8.\n- 2026-12-24: Global rule 9.",
                    }
                ],
            }
        )
        self.assertEqual(res_9["status"], "written")

        doc_json_9 = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "doctor", "--json"],
            cwd=self.vault,
            env=self.env_en,
        )
        opening_9 = json.loads(doc_json_9.stdout)["companion_rules_opening"]
        self.assertEqual(opening_9["global_rules"], 9)
        self.assertEqual(opening_9["scoped_rules"], 4)
        self.assertEqual(opening_9["global_rule_cap"], 8)

        card_en_9 = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "--human", "doctor"],
            cwd=self.vault,
            env=self.env_en,
        )
        self.assertIn("1 item needs attention", card_en_9.stdout)
        self.assertIn("Attention", card_en_9.stdout)
        self.assertIn("Rules.md has 9 global rules (soft cap 8)", card_en_9.stdout)
        self.assertNotIn("küresel kural", card_en_9.stdout)

        card_tr_9 = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "--human", "doctor"],
            cwd=self.vault,
            env=self.env_tr,
        )
        self.assertIn("1 item needs attention", card_tr_9.stdout)
        self.assertIn("Attention", card_tr_9.stdout)
        self.assertIn("Rules.md has 9 global rules (soft cap 8)", card_tr_9.stdout)
        self.assertNotIn("küresel kural", card_tr_9.stdout)

        verbose_en_9 = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "--human", "doctor", "--verbose"],
            cwd=self.vault,
            env=self.env_en,
        )
        self.assertIn("Rules.md has 9 global rules (soft cap 8)", verbose_en_9.stdout)
        self.assertNotIn("küresel kural", verbose_en_9.stdout)

        verbose_tr_9 = _run(
            [sys.executable, "-B", str(self.vault / "vesper.py"), "--human", "doctor", "--verbose"],
            cwd=self.vault,
            env=self.env_tr,
        )
        self.assertIn("Rules.md has 9 global rules (soft cap 8)", verbose_tr_9.stdout)
        self.assertNotIn("küresel kural", verbose_tr_9.stdout)

    def test_session_start_thresholds_and_zero_pyc(self) -> None:
        self._install()
        hook = self.vault / ".claude" / "scripts" / "vesper_hook.py"

        def run_session_start(session_id: str) -> str:
            res = _run(
                [
                    sys.executable,
                    "-B",
                    str(hook),
                    "--vault",
                    str(self.vault),
                    "--state",
                    str(self.state),
                    "--harness",
                    "claude",
                ],
                cwd=self.vault,
                env=self.env_en,
                stdin=json.dumps({"hook_event_name": "SessionStart", "session_id": session_id, "source": "startup"}),
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            payload = json.loads(res.stdout)
            return payload.get("hookSpecificOutput", {}).get("additionalContext", "")

        def set_rules(global_n: int, scoped_n: int) -> None:
            cur = self._note_read("memory/Rules.md")
            self._note_edit(
                {
                    "source": "memory/Rules.md",
                    "expected_sha256": cur["sha256"],
                    "edits": [{"old": ("# Rules" + cur["content"].split("# Rules", 1)[1]), "new": _rules_doc(global_n, scoped_n)}],
                }
            )

        # 8 global + 8 scoped = 16 bullets, only 8 global -> silent at SessionStart
        set_rules(8, 8)
        ctx_8_8 = run_session_start("s-8-8")
        self.assertNotIn("Memory hygiene: Rules.md", ctx_8_8)

        # 9 global (above doctor cap 8, at or below session cap 12) -> silent at SessionStart
        set_rules(9, 2)
        ctx_9 = run_session_start("s-9")
        self.assertNotIn("Memory hygiene: Rules.md", ctx_9)

        # 12 global (exactly at session cap 12) -> silent at SessionStart
        set_rules(12, 0)
        ctx_12 = run_session_start("s-12")
        self.assertNotIn("Memory hygiene: Rules.md", ctx_12)

        # 13 short global rules (not clipped, above session cap 12) -> single-line notice
        set_rules(13, 0)
        ctx_13 = run_session_start("s-13")
        self.assertIn("Memory hygiene: Rules.md has 13 global rules", ctx_13)
        self.assertNotIn("opens clipped", ctx_13)

        # Zero .pyc / __pycache__ inside the vault
        pyc = [p for p in self.vault.rglob("*") if p.name == "__pycache__" or p.suffix == ".pyc"]
        self.assertEqual(pyc, [])


if __name__ == "__main__":
    unittest.main()
