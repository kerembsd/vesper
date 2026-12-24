"""Workflows, state mutations, analytics, compaction, and concurrency tests."""
from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL = REPO_ROOT / "install.py"


def _clean_env(home: Path, *, session_id: str | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CLAUDE_", "CODEX_", "ANTIGRAVITY_", "GEMINI_", "BEYIN_", "VESPER_"))
    }
    env["HOME"] = str(home)
    env["XDG_STATE_HOME"] = str(home / ".local" / "state")
    env["TMPDIR"] = str(home / "tmp")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["VESPER_LANG"] = "en"
    env["NO_COLOR"] = "1"
    if session_id:
        env["CLAUDE_CODE_SESSION_ID"] = session_id
    return env


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        input=stdin,
        text=True,
        capture_output=True,
        timeout=30,
    )


class WorkflowsConcurrencyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vesper-test-workflows-"))
        self.home = self.tmp / "home"
        (self.home / "tmp").mkdir(parents=True)
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        self.vault.mkdir()
        self.env = _clean_env(self.home, session_id="qa-session-0001")
        self.assertEqual(
            _run([sys.executable, "-B", str(INSTALL), "--vault", str(self.vault), "--state", str(self.state)], cwd=REPO_ROOT, env=self.env).returncode,
            0,
        )
        self.assertEqual(
            _run([sys.executable, "-B", str(self.vault / "vesper.py"), "sync"], cwd=self.vault, env=self.env).returncode,
            0,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _vesper(self, *args: str, stdin: str | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return _run([sys.executable, "-B", str(self.vault / "vesper.py"), *args], cwd=self.vault, env=env or self.env, stdin=stdin)

    def test_note_task_crud_and_empty_task_update_noop(self) -> None:
        # note-create with idempotency
        payload = {
            "source": "knowledge/alpha.md",
            "text": "# Alpha\n\nInitial alpha body.\n",
            "metadata": {"id": "note-alpha-1", "title": "Alpha", "visibility": "internal"},
            "idempotency_key": "k-alpha-1",
        }
        c1 = self._vesper("--json", "note-create", "--file", "-", stdin=json.dumps(payload))
        self.assertEqual(c1.returncode, 0, c1.stderr)
        c2 = self._vesper("--json", "note-create", "--file", "-", stdin=json.dumps(payload))
        self.assertEqual(c2.returncode, 0, c2.stderr)
        self.assertTrue(json.loads(c2.stdout).get("idempotent"))

        # note-read + note-edit + conflict
        r = self._vesper("note-read", "knowledge/alpha.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        sha = json.loads(r.stdout)["sha256"]
        edit = self._vesper(
            "note-edit", "--file", "-",
            stdin=json.dumps({
                "source": "knowledge/alpha.md",
                "expected_sha256": sha,
                "edits": [{"old": "Initial alpha body.", "new": "Updated alpha body."}],
            }),
        )
        self.assertEqual(edit.returncode, 0, edit.stderr)
        stale = self._vesper(
            "note-edit", "--file", "-",
            stdin=json.dumps({
                "source": "knowledge/alpha.md",
                "expected_sha256": sha,
                "edits": [{"old": "Updated", "new": "Bad"}],
            }),
        )
        self.assertEqual(stale.returncode, 2)

        # task-create & task-update (empty changes must NOT bump revision)
        t = self._vesper(
            "--json", "task-create", "--file", "-",
            stdin=json.dumps({
                "source": "tasks/t1.md",
                "text": "# Task 1\n",
                "metadata": {"id": "task-1", "title": "Task 1", "owner": "qa", "status": "active", "visibility": "internal"},
            }),
        )
        self.assertEqual(t.returncode, 0, t.stderr)
        rev1 = json.loads(t.stdout)["revision"]
        noop = self._vesper(
            "--json", "task-update", "--file", "-",
            stdin=json.dumps({"id": "task-1", "expected_revision": rev1, "changes": {}}),
        )
        self.assertEqual(noop.returncode, 0, noop.stderr)
        noop_data = json.loads(noop.stdout)
        self.assertEqual(noop_data["revision"], rev1)
        self.assertTrue(noop_data.get("unchanged"))

        upd = self._vesper(
            "--json", "task-update", "--file", "-",
            stdin=json.dumps({"id": "task-1", "expected_revision": rev1, "changes": {"status": "waiting"}}),
        )
        self.assertEqual(upd.returncode, 0, upd.stderr)
        self.assertEqual(json.loads(upd.stdout)["revision"], rev1 + 1)

    def test_receipt_undo_journey_and_ingest_batch_atomicity(self) -> None:
        # create note outside session, then edit inside session to test receipt + evidence + session-undo restore
        nc = self._vesper(
            "--json", "note-create", "--file", "-",
            stdin=json.dumps({
                "source": "notes/u.md",
                "text": "# Undo\n\nOriginal.\n",
                "metadata": {"title": "Undo", "visibility": "internal"},
            }),
            env=_clean_env(self.home),
        )
        self.assertEqual(nc.returncode, 0, nc.stderr)
        sha = json.loads(self._vesper("note-read", "notes/u.md").stdout)["sha256"]
        self._vesper(
            "note-edit", "--file", "-",
            stdin=json.dumps({
                "source": "notes/u.md",
                "expected_sha256": sha,
                "edits": [{"old": "Original.", "new": "Changed."}],
            }),
        )
        rec = self._vesper(
            "--json", "receipt",
            "--harness", "claude",
            "--event-id", "evt-qa-1",
            "--summary", "Updated undo note",
            "--ref", "notes/u.md",
        )
        self.assertEqual(rec.returncode, 0, rec.stderr)
        self.assertEqual(json.loads(rec.stdout)["evidence"]["status"], "verified")

        # journey must work cleanly (no ImportError: source_filter)
        j = self._vesper("--json", "journey")
        self.assertEqual(j.returncode, 0, j.stderr)
        self.assertIn("months", json.loads(j.stdout))

        # ingest batch with invalid second record must NOT commit first record
        bad_batch = self._vesper(
            "--json", "ingest", "--file", "-",
            stdin=json.dumps([
                {"id": "good-rec-1", "kind": "fact", "title": "Good", "text": "ok", "source": "notes/u.md", "visibility": "internal"},
                {"id": "bad-rec-2"},
            ]),
        )
        self.assertEqual(bad_batch.returncode, 1)
        hist = self._vesper("--json", "history", "good-rec-1")
        self.assertEqual(hist.returncode, 0, hist.stderr)
        self.assertEqual(json.loads(hist.stdout), [])

        # Empty / missing-field receipt returns clean ValueError (not raw KeyError)
        bad_rc = self._vesper("--json", "receipt", "--file", "-", stdin="{}")
        self.assertEqual(bad_rc.returncode, 1)
        self.assertEqual(json.loads(bad_rc.stderr)["error"], "ValueError")
        self.assertIn("event_id", json.loads(bad_rc.stderr)["message"])

        # session-undo plan + apply restores Original.
        plan = self._vesper("session-undo", "--session", "qa-session-0001", "--client", "claude")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        plan_id = json.loads(plan.stdout)["plan_id"]
        applied = self._vesper("session-undo", "--session", "qa-session-0001", "--client", "claude", "--apply", plan_id)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("Original.", (self.vault / "notes" / "u.md").read_text(encoding="utf-8"))

    def test_concurrency_and_sqlite_integrity(self) -> None:
        # Prepare notes for concurrent edits
        for name in ("a", "b", "race"):
            nc = self._vesper(
                "--json", "note-create", "--file", "-",
                stdin=json.dumps({
                    "source": f"notes/{name}.md",
                    "text": f"# {name}\n\nBASE\n",
                    "metadata": {"title": name, "visibility": "internal"},
                }),
            )
            self.assertEqual(nc.returncode, 0, nc.stderr)
        shas = {n: json.loads(self._vesper("note-read", f"notes/{n}.md").stdout)["sha256"] for n in ("a", "b", "race")}
        hook = self.vault / ".claude" / "scripts" / "vesper_hook.py"
        barrier = threading.Barrier(8)

        def run_task(fn):
            barrier.wait(timeout=10)
            return fn()

        jobs = [
            lambda: self._vesper("--json", "sync"),
            lambda: self._vesper("--json", "context", "--harness", "claude", "BASE"),
            lambda: self._vesper("--json", "search", "BASE"),
            lambda: self._vesper("note-edit", "--file", "-", stdin=json.dumps({"source": "notes/a.md", "expected_sha256": shas["a"], "edits": [{"old": "BASE", "new": "DONE-A"}]})),
            lambda: self._vesper("note-edit", "--file", "-", stdin=json.dumps({"source": "notes/b.md", "expected_sha256": shas["b"], "edits": [{"old": "BASE", "new": "DONE-B"}]})),
            lambda: self._vesper("note-edit", "--file", "-", stdin=json.dumps({"source": "notes/race.md", "expected_sha256": shas["race"], "edits": [{"old": "BASE", "new": "RACE-1"}]})),
            lambda: self._vesper("note-edit", "--file", "-", stdin=json.dumps({"source": "notes/race.md", "expected_sha256": shas["race"], "edits": [{"old": "BASE", "new": "RACE-2"}]})),
            lambda: _run([sys.executable, "-B", str(hook), "--vault", str(self.vault), "--state", str(self.state), "--harness", "claude"], cwd=self.vault, env=self.env, stdin=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "conc-1", "prompt": "BASE"})),
        ]

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(run_task, jobs))

        # Both distinct edits succeed; exactly one of the two racing edits succeeds (0) and the other conflicts (2)
        self.assertEqual(results[0].returncode, 0, results[0].stderr)
        self.assertEqual(results[1].returncode, 0, results[1].stderr)
        self.assertEqual(results[2].returncode, 0, results[2].stderr)
        self.assertEqual(results[3].returncode, 0, results[3].stderr)
        self.assertEqual(results[4].returncode, 0, results[4].stderr)
        self.assertEqual(sorted([results[5].returncode, results[6].returncode]), [0, 2])
        self.assertEqual(results[7].returncode, 0, results[7].stderr)

        for db_file in self.state.glob("*.sqlite3"):
            if db_file.stat().st_size == 0:
                continue
            with sqlite3.connect(db_file) as conn:
                check = conn.execute("PRAGMA integrity_check").fetchall()
                self.assertEqual(check, [("ok",)], f"{db_file.name}: {check}")


if __name__ == "__main__":
    unittest.main()
