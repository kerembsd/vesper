"""Regression tests for deterministic runtime-owned created_at / updated_at timestamps."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class DeterministicTimestampsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vesper-ts-"))
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        (self.vault / "knowledge").mkdir(parents=True)
        (self.vault / "tasks").mkdir(parents=True)
        self.state.mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _record(self, engine, rid: str) -> dict:
        with engine.store._connect() as db:
            row = db.execute("SELECT payload FROM records WHERE id=?", (rid,)).fetchone()
        self.assertIsNotNone(row, f"missing record {rid}")
        return json.loads(row[0])

    def test_undated_note_and_task_create_get_utc_timestamps(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        engine = SyncEngine(self.vault, self.state)

        # note_create without any dates
        engine.note_create("knowledge/n1.md", "Body one.", {"id": "n1"})
        r1 = self._record(engine, "n1")
        self.assertRegex(r1["created_at"], TS_RE)
        self.assertRegex(r1["updated_at"], TS_RE)
        self.assertEqual(r1["created_at"], r1["updated_at"])

        # note_edit creating a plain markdown note WITHOUT frontmatter
        edit_note(engine, {
            "source": "knowledge/plain-new.md",
            "expected_sha256": None,
            "content": "# Plain Title\n\nNo frontmatter supplied.\n",
        })
        plain_text = (self.vault / "knowledge/plain-new.md").read_text(encoding="utf-8")
        self.assertTrue(plain_text.startswith("---\n"), plain_text)
        self.assertRegex(plain_text, r'(?m)^created_at:\s*"?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"?$')
        self.assertRegex(plain_text, r'(?m)^updated_at:\s*"?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"?$')
        self.assertIn("# Plain Title\n\nNo frontmatter supplied.\n", plain_text)

        # note_edit creating a note WITH frontmatter (no dates)
        edit_note(engine, {
            "source": "knowledge/fm-new.md",
            "expected_sha256": None,
            "content": '---\n{"id": "fm-new-1", "title": "FM"}\n---\nBody.\n',
        })
        rfm = self._record(engine, "fm-new-1")
        self.assertRegex(rfm["created_at"], TS_RE)
        self.assertRegex(rfm["updated_at"], TS_RE)
        self.assertEqual(rfm["created_at"], rfm["updated_at"])

        # task_create without any dates
        t = engine.task_create("tasks/t1.md", "Task body.", {"id": "t1", "owner": "kerem", "status": "active"})
        self.assertRegex(t["created_at"], TS_RE)
        self.assertRegex(t["updated_at"], TS_RE)
        self.assertEqual(t["created_at"], t["updated_at"])

    def test_model_cannot_write_modify_or_delete_system_timestamps(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        engine = SyncEngine(self.vault, self.state)

        # note_create rejects manual created_at / updated_at (valid or invalid)
        for bad_meta in (
            {"id": "m1", "created_at": "2020-01-01T00:00:00Z"},
            {"id": "m2", "updated_at": "2020-01-01T00:00:00Z"},
            {"id": "m3", "updated_at": "bad-date"},
        ):
            target = self.vault / f"knowledge/{bad_meta['id']}.md"
            with self.assertRaises(ValueError):
                engine.note_create(f"knowledge/{bad_meta['id']}.md", "Body.", bad_meta)
            self.assertFalse(target.exists())

        # task_create rejects manual created_at / updated_at
        for field in ("created_at", "updated_at"):
            target = self.vault / f"tasks/bad-{field}.md"
            with self.assertRaises(ValueError):
                engine.task_create(
                    f"tasks/bad-{field}.md",
                    "Task.",
                    {"id": f"bad-{field}", "owner": "kerem", "status": "active", field: "2020-01-01T00:00:00Z"},
                )
            self.assertFalse(target.exists())

        # note_edit (create) rejects manual created_at / updated_at
        for field in ("created_at", "updated_at"):
            target = self.vault / f"knowledge/ne-bad-{field}.md"
            with self.assertRaises(ValueError):
                edit_note(engine, {
                    "source": f"knowledge/ne-bad-{field}.md",
                    "expected_sha256": None,
                    "content": f'---\n{{"id": "ne-bad-{field}", "{field}": "2020-01-01T00:00:00Z"}}\n---\nBody.\n',
                })
            self.assertFalse(target.exists())

        # note_edit (existing) rejects modifying or deleting created_at / updated_at
        engine.note_create("knowledge/protected.md", "Original.", {"id": "prot-1"})
        rec = self._record(engine, "prot-1")
        snap = engine.note_read("knowledge/protected.md")
        with self.assertRaises(ValueError):
            edit_note(engine, {
                "source": "knowledge/protected.md",
                "expected_sha256": snap["sha256"],
                "edits": [{"old": f'"created_at": "{rec["created_at"]}"', "new": '"created_at": "2019-01-01T00:00:00Z"'}],
            })
        with self.assertRaises(ValueError):
            edit_note(engine, {
                "source": "knowledge/protected.md",
                "expected_sha256": snap["sha256"],
                "edits": [{"old": f'"updated_at": "{rec["updated_at"]}"', "new": '"updated_at": "2019-01-01T00:00:00Z"'}],
            })
        created_line = next(line for line in snap["content"].splitlines(keepends=True) if '"created_at":' in line)
        with self.assertRaises(ValueError):
            edit_note(engine, {
                "source": "knowledge/protected.md",
                "expected_sha256": snap["sha256"],
                "edits": [{"old": created_line, "new": ""}],
            })
        self.assertEqual(engine.note_read("knowledge/protected.md")["sha256"], snap["sha256"])

        # task_update rejects manual updated_at / created_at
        t = engine.task_create("tasks/tp.md", "Task.", {"id": "tp-1", "owner": "kerem", "status": "active", "due_at": "2027-01-15"})
        for field in ("updated_at", "created_at"):
            with self.assertRaises(ValueError):
                engine.update_task("tp-1", t["revision"], {field: "2020-01-01T00:00:00Z"})
        after_t = self._record(engine, "tp-1")
        self.assertEqual(after_t["revision"], t["revision"])
        self.assertEqual(after_t["updated_at"], t["updated_at"])

        # due_at and custom event dates remain model-writable
        upd_due = engine.update_task("tp-1", t["revision"], {"due_at": "2027-02-01"})
        self.assertEqual(upd_due["due_at"], "2027-02-01")
        engine.note_create("knowledge/ev.md", "Meeting.", {"id": "ev-1", "facts": {"event_date": "2026-12-20"}})
        self.assertEqual(self._record(engine, "ev-1")["facts"]["event_date"], "2026-12-20")

    def test_real_edit_noop_and_delayed_idempotent_retry(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        engine = SyncEngine(self.vault, self.state)

        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-25T10:00:00Z"):
            c1 = engine.note_create("knowledge/idem.md", "First.", {"id": "idem-1"}, idempotency_key="idem-note-1")
            t1 = engine.task_create("tasks/idem-t.md", "Task.", {"id": "idem-t1", "owner": "kerem", "status": "active"})

        # Delayed idempotent retry must NOT change timestamps or hash
        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-25T12:00:00Z"):
            c2 = engine.note_create("knowledge/idem.md", "First.", {"id": "idem-1"}, idempotency_key="idem-note-1")
            self.assertEqual(c2["sha256"], c1["sha256"])
            rec = self._record(engine, "idem-1")
            self.assertEqual(rec["created_at"], "2026-12-25T10:00:00Z")
            self.assertEqual(rec["updated_at"], "2026-12-25T10:00:00Z")

            # No-op note_edit leaves updated_at and sha256 untouched
            snap = engine.note_read("knowledge/idem.md")
            noop_ne = edit_note(engine, {
                "source": "knowledge/idem.md",
                "expected_sha256": snap["sha256"],
                "edits": [{"old": "First.", "new": "First."}],
            })
            self.assertEqual(noop_ne["status"], "unchanged")
            self.assertEqual(noop_ne["sha256"], snap["sha256"])

            # No-op task_update (empty or identical value) leaves revision and updated_at untouched
            noop_t1 = engine.update_task("idem-t1", t1["revision"], {})
            self.assertTrue(noop_t1.get("unchanged"))
            self.assertEqual(noop_t1["updated_at"], "2026-12-25T10:00:00Z")
            noop_t2 = engine.update_task("idem-t1", t1["revision"], {"status": "active"})
            self.assertTrue(noop_t2.get("unchanged"))
            self.assertEqual(noop_t2["revision"], t1["revision"])
            self.assertEqual(noop_t2["updated_at"], "2026-12-25T10:00:00Z")

            # Real note_edit preserves created_at and advances updated_at
            edited = edit_note(engine, {
                "source": "knowledge/idem.md",
                "expected_sha256": snap["sha256"],
                "edits": [{"old": "First.", "new": "Second."}],
                "idempotency_key": "idem-edit-1",
            })
            rec2 = self._record(engine, "idem-1")
            self.assertEqual(rec2["created_at"], "2026-12-25T10:00:00Z")
            self.assertEqual(rec2["updated_at"], "2026-12-25T12:00:00Z")

            # Real task_update preserves created_at, advances updated_at and revision
            upd_t = engine.update_task("idem-t1", t1["revision"], {"status": "done"})
            self.assertEqual(upd_t["created_at"], "2026-12-25T10:00:00Z")
            self.assertEqual(upd_t["updated_at"], "2026-12-25T12:00:00Z")
            self.assertEqual(upd_t["revision"], t1["revision"] + 1)

        # Delayed idempotent retry of note_edit keeps original hash & timestamp
        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-25T15:00:00Z"):
            replay_edit = edit_note(engine, {
                "source": "knowledge/idem.md",
                "expected_sha256": snap["sha256"],
                "edits": [{"old": "First.", "new": "Second."}],
                "idempotency_key": "idem-edit-1",
            })
            self.assertEqual(replay_edit["sha256"], edited["sha256"])
            rec3 = self._record(engine, "idem-1")
            self.assertEqual(rec3["updated_at"], "2026-12-25T12:00:00Z")

    def test_old_user_note_sync_readonly_bom_crlf_and_no_fabricated_created_at(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        old_path = self.vault / "knowledge/legacy-bom-crlf.md"
        original_bytes = "\ufeff# Legacy Note\r\n\r\nOld user content.\r\n".encode("utf-8")
        old_path.write_bytes(original_bytes)

        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        # Sync is strictly read-only for source files
        self.assertEqual(old_path.read_bytes(), original_bytes)

        # Real edit preserves BOM + CRLF + body, adds updated_at, NEVER fabricates created_at
        snap = engine.note_read("knowledge/legacy-bom-crlf.md")
        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-25T18:30:00Z"):
            edit_note(engine, {
                "source": "knowledge/legacy-bom-crlf.md",
                "expected_sha256": snap["sha256"],
                "edits": [{"old": "Old user content.", "new": "Updated user content."}],
            })
        raw_after = old_path.read_bytes()
        self.assertTrue(raw_after.startswith(b"\xef\xbb\xbf"), "BOM must be preserved")
        text_after = raw_after.decode("utf-8")
        self.assertIn("\r\n", text_after)
        self.assertNotIn("created_at", text_after)
        self.assertIn('updated_at: "2026-12-25T18:30:00Z"\r\n', text_after)
        self.assertIn("Updated user content.\r\n", text_after)

    def test_timezone_independence_always_utc_z(self) -> None:
        from vesper.sync import SyncEngine

        old_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "Asia/Tokyo"
            if hasattr(time, "tzset"):
                time.tzset()
            engine = SyncEngine(self.vault, self.state)
            engine.note_create("knowledge/tz.md", "TZ test.", {"id": "tz-1"})
            rec = self._record(engine, "tz-1")
            self.assertTrue(rec["created_at"].endswith("Z"))
            self.assertTrue(rec["updated_at"].endswith("Z"))
            self.assertRegex(rec["created_at"], TS_RE)
        finally:
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            if hasattr(time, "tzset"):
                time.tzset()

    def test_failed_writes_do_not_change_timestamps_revision_or_hash(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        engine = SyncEngine(self.vault, self.state)
        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-25T09:00:00Z"):
            engine.note_create("knowledge/keep.md", "Keep.", {"id": "keep-1", "project": "alpha"})
        snap = engine.note_read("knowledge/keep.md")

        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-25T21:00:00Z"):
            # Invalid type edit fails before write
            with self.assertRaises(ValueError):
                edit_note(engine, {
                    "source": "knowledge/keep.md",
                    "expected_sha256": snap["sha256"],
                    "edits": [{"old": '"project": "alpha"', "new": '"project": 42'}],
                })
        self.assertEqual(engine.note_read("knowledge/keep.md")["sha256"], snap["sha256"])
        rec = self._record(engine, "keep-1")
        self.assertEqual(rec["updated_at"], "2026-12-25T09:00:00Z")

    def test_duplicate_json_keys_fail_closed_preserved_on_note_edit(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        cases = [
            (
                "dup-vis",
                '{"id": "dup-vis", "visibility": "private", "visibility": "public"}',
                "visibility",
                "private",
                '"visibility": "private"',
            ),
            (
                "dup-rem",
                '{"id": "dup-rem", "remote_allowed": false, "remote_allowed": true}',
                "remote_allowed",
                False,
                '"remote_allowed": false',
            ),
            (
                "dup-sens",
                '{"id": "dup-sens", "sensitivity": "restricted", "sensitivity": "normal"}',
                "sensitivity",
                "restricted",
                '"sensitivity": "restricted"',
            ),
            (
                "dup-trust",
                '{"id": "dup-trust", "trusted": false, "trusted": true}',
                "trust",
                "untrusted",
                '"trusted": false',
            ),
        ]
        engine = SyncEngine(self.vault, self.state)
        for rid, header, field, expected, raw_marker in cases:
            path = self.vault / f"knowledge/{rid}.md"
            path.write_text(f"---\n{header}\n---\nOld body.\n", encoding="utf-8")
        engine.sync()

        for rid, _header, field, expected, raw_marker in cases:
            snap = engine.note_read(f"knowledge/{rid}.md")
            edit_note(engine, {
                "source": f"knowledge/{rid}.md",
                "expected_sha256": snap["sha256"],
                "edits": [{"old": "Old body.", "new": "New body."}],
            })
            disk = (self.vault / f"knowledge/{rid}.md").read_text(encoding="utf-8")
            self.assertIn(raw_marker, disk, f"{rid} lost fail-closed duplicate key on disk")
            rec = self._record(engine, rid)
            self.assertEqual(rec.get(field), expected, f"{rid} {field} weakened after note-edit")
            self.assertRegex(rec["updated_at"], TS_RE)

    def test_note_edit_rejects_unicode_escaped_secret_keys_and_values(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note
        from vesper.preferences import save as save_prefs

        save_prefs(self.vault, {"secret_filter": True})
        escaped_key = r"\u0073k-a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"
        engine = SyncEngine(self.vault, self.state)

        # Create cases: escaped secret value, escaped secret key name, escaped secret in earlier duplicate key
        create_cases = [
            ("esc-val", f'{{"id": "esc-val", "api_key": "{escaped_key}"}}'),
            ("esc-key", f'{{"id": "esc-key", "{escaped_key}": "hello"}}'),
            ("esc-dup", f'{{"id": "esc-dup", "api_key": "{escaped_key}", "api_key": "safe"}}'),
        ]
        for rid, header in create_cases:
            target = self.vault / f"knowledge/{rid}.md"
            with self.assertRaises(ValueError, msg=f"{rid} should have been rejected"):
                edit_note(engine, {
                    "source": f"knowledge/{rid}.md",
                    "expected_sha256": None,
                    "content": f"---\n{header}\n---\nClean body.\n",
                })
            self.assertFalse(target.exists(), f"{rid} must not be written to disk")

        # Existing clean note edit trying to inject escaped secret value or key
        engine.note_create("knowledge/clean-esc.md", "Clean body.", {"id": "clean-esc-1", "title": "Clean"})
        snap = engine.note_read("knowledge/clean-esc.md")
        for injection in (
            f'"api_key": "{escaped_key}", ',
            f'"{escaped_key}": "hello", ',
        ):
            with self.assertRaises(ValueError):
                edit_note(engine, {
                    "source": "knowledge/clean-esc.md",
                    "expected_sha256": snap["sha256"],
                    "edits": [{"old": '"title": "Clean"', "new": f'{injection}"title": "Clean"'}],
                })
            self.assertEqual(engine.note_read("knowledge/clean-esc.md")["sha256"], snap["sha256"])


if __name__ == "__main__":
    unittest.main()
