"""Independent checks for runtime timestamp coverage beyond ordinary notes."""
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from vesper.frontmatter import parse
from vesper.sync import SyncEngine
from vesper.notes import apply, read


class RuntimeTimestampCoverage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # macOS may expose its temporary root through /var -> /private/var.
        # Use the canonical vault root, as the production compaction caller does.
        root = Path(self.tmp.name).resolve()
        self.vault = root / "vault"
        self.state = root / "state"
        self.vault.mkdir()
        self.state.mkdir()

    def test_seeds_and_real_companion_edits_get_clock_not_model(self):
        from vesper.companion import initialize
        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-25T22:00:00Z"):
            initialize(self.vault, self.state)
        for name in ("Core", "Rules", "Journal", "Session", "Threads"):
            f = self.vault / f"memory/{name}.md"
            meta, body = parse(f.read_text())
            self.assertEqual(meta.get("created_at"), "2026-12-25T22:00:00Z", name)
            self.assertEqual(meta.get("updated_at"), "2026-12-25T22:00:00Z", name)
        engine = SyncEngine(self.vault, self.state)
        src = "memory/Core.md"
        snap = read(engine, src)
        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-26T01:00:00Z"):
            apply(engine, {"source":src,"expected_sha256":snap["sha256"],"edits":[{"old":"# Core","new":"# Core\n\nKerem prefers clear answers."}]})
        new = read(engine, src)
        meta, _ = parse(new["content"])
        self.assertEqual(meta["created_at"], "2026-12-25T22:00:00Z")
        self.assertEqual(meta["updated_at"], "2026-12-26T01:00:00Z")
        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-26T02:00:00Z"):
            apply(engine, {"source":src,"expected_sha256":new["sha256"],"edits":[{"old":"# Core","new":"# Core"}]})
        self.assertEqual(read(engine, src)["sha256"], new["sha256"])

    def test_legacy_companion_edit_does_not_invent_creation(self):
        f = self.vault / "memory/Journal.md"
        f.parent.mkdir()
        f.write_bytes(b"# Journal\r\n\r\nOld observation.\r\n")
        engine = SyncEngine(self.vault, self.state)
        snap = read(engine, "memory/Journal.md")
        with mock.patch("vesper.frontmatter.utc_now_iso", return_value="2026-12-26T01:00:00Z"):
            apply(engine, {"source":"memory/Journal.md","expected_sha256":snap["sha256"],"edits":[{"old":"Old observation.","new":"Old observation. New detail."}]})
        raw=f.read_bytes()
        self.assertIn(b'updated_at: "2026-12-26T01:00:00Z"\r\n', raw)
        self.assertNotIn(b"created_at",raw)
        self.assertIn(b"# Journal\r\n\r\nOld observation. New detail.\r\n",raw)

    def test_checkpoint_rejects_untrusted_clock_override(self):
        from vesper.checkpoint import run_checkpoint
        engine = SyncEngine(self.vault, self.state)
        before=list(self.vault.rglob("*.md"))
        with self.assertRaisesRegex(ValueError, "runtime"):
            run_checkpoint(engine,self.vault,self.state,{"card":{"label":"Test","body":"Decision"},"now":"2000-01-01T00:00:00Z"},harness="codex",session="test-session")
        self.assertEqual(list(self.vault.rglob("*.md")),before)

    def test_decision_ledger_creation_and_update_keep_source_date(self):
        from vesper.compact import _record_decisions
        target=self.vault/"memory";target.mkdir()
        heading="## 2025-01-01 12:00 · old decision"
        with mock.patch("vesper.frontmatter.utc_now_iso",return_value="2026-12-26T01:00:00Z"):
            self.assertEqual(_record_decisions(target,self.vault,[(heading,"**Decision:** Keep A")],"memory/Archive/a.md","\n"),1)
        p=target/"Decisions.md"; original=p.read_bytes()
        meta,body=parse(original.decode())
        self.assertEqual(meta.get("created_at"),"2026-12-26T01:00:00Z")
        self.assertEqual(meta.get("updated_at"),"2026-12-26T01:00:00Z")
        self.assertIn(heading,body)
        with mock.patch("vesper.frontmatter.utc_now_iso",return_value="2026-12-26T02:00:00Z"):
            self.assertEqual(_record_decisions(target,self.vault,[(heading,"**Decision:** Keep A")],"memory/Archive/a.md","\n"),0)
        self.assertEqual(p.read_bytes(),original)

    def test_entry_timestamp_opt_in_and_replay(self):
        engine=SyncEngine(self.vault,self.state)
        src="memory/Journal.md"
        request={"source":src,"expected_sha256":None,
                 "content":"# Journal\n\n## {{vesper:now}} Gözlem\nReal event: 2024-01-01.\n","stamp_entries":True,
                 "idempotency_key":"journal-1"}
        with mock.patch("vesper.frontmatter.utc_now_iso",return_value="2026-12-26T01:02:03Z"):
            apply(engine,request)
        raw=(self.vault/src).read_bytes()
        meta,body=parse(raw.decode())
        self.assertEqual(meta["created_at"],"2026-12-26T01:02:03Z")
        self.assertIn("## 2026-12-26T01:02:03Z Gözlem",body)
        self.assertIn("Real event: 2024-01-01.",body)
        with mock.patch("vesper.frontmatter.utc_now_iso",return_value="2026-12-27T01:02:03Z"):
            apply(engine,request)
        self.assertEqual((self.vault/src).read_bytes(),raw)
        apply(engine,{"source":"notes/literal.md","expected_sha256":None,"content":"## {{vesper:now}} Literal documentation\n"})
        self.assertIn("{{vesper:now}}",(self.vault/"notes/literal.md").read_text())

    def test_session_heading_runtime_only_and_checkpoint_idempotency(self):
        from vesper.checkpoint import run_checkpoint
        from vesper.companion import initialize
        from vesper.note_fs import NoteConflict
        initialize(self.vault,self.state)
        engine=SyncEngine(self.vault,self.state)
        src="memory/Session.md"
        snap=read(engine,src)
        with self.assertRaisesRegex(ValueError, "runtime-owned"):
            apply(engine,{"source":src,"expected_sha256":snap["sha256"],
                   "edits":[{"old":"# Session","new":"# Session\n\n## 2000-01-01 00:00 · fake · deadbeef"}]})
        self.assertEqual(read(engine,src)["sha256"],snap["sha256"])
        card={"card":{"label":"Topic","body":"**Decision:** Keep A"}}
        start=dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        res=run_checkpoint(engine,self.vault,self.state,card,harness="codex",session="day-test")
        self.assertEqual(res["steps"]["card"],"written",res)
        current=read(engine,src)
        end=dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        self.assertTrue(any("## "+x+" · Topic · " in current["content"] for x in (start,end)))
        self.assertRegex(parse(current["content"])[0]["updated_at"],r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        res=run_checkpoint(engine,self.vault,self.state,card,harness="codex",session="day-test")
        self.assertEqual(res["steps"]["card"],"unchanged",res)
        self.assertEqual(read(engine,src)["sha256"],current["sha256"])

    def test_raw_edit_notice_does_not_mutate_external_notes(self):
        from vesper.hygiene import direct_memory_write_notice
        f=self.vault/"notes/foreign.md";f.parent.mkdir()
        f.write_text("User wrote this on phone.\n",encoding="utf-8")
        payload={"tool_input":{"file_path":str(f)}}
        self.assertIn("bypass runtime timestamps",direct_memory_write_notice(self.vault,payload))
        self.assertEqual(f.read_text(),"User wrote this on phone.\n")
        self.assertEqual(direct_memory_write_notice(self.vault,{"tool_input":{"file_path":str(self.vault.parent/"outside.md")}}),"")
        engine=SyncEngine(self.vault,self.state)
        engine.sync()
        self.assertEqual(f.read_text(),"User wrote this on phone.\n")
