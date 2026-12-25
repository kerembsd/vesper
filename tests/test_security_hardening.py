"""Synthetic regression tests for Vesper security & efficiency hardening (3.33.0 ports)."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class SecurityHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vesper-sec-"))
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        self.vault.mkdir(parents=True)
        self.state.mkdir(parents=True)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_1_case_insensitive_remote_allowed_and_sensitivity_fail_closed(self) -> None:
        from vesper.core_text import effective_remote_allowed, normalize_privacy_metadata
        from vesper.frontmatter import parse, remote_allowed
        from vesper.jev import advisor_gate
        from vesper.core import MemoryStore

        # Case-variant remote_allowed: False wins on conflict, emits warning
        raw_conflict = {
            "Remote_Allowed": True,
            "remote_allowed": False,
            "title": "Secret plan",
        }
        norm, warnings, conflict = normalize_privacy_metadata(raw_conflict)
        self.assertIs(norm["remote_allowed"], False)
        self.assertTrue(conflict)
        self.assertTrue(warnings)

        # Case-variant string falsy
        norm2, warnings2, _ = normalize_privacy_metadata({"REMOTE_ALLOWED": "hayır"})
        self.assertIs(norm2["remote_allowed"], False)
        self.assertTrue(warnings2)

        # Case-variant sensitivity: restricted wins on conflict
        norm3, warnings3, conflict3 = normalize_privacy_metadata({
            "Sensitivity": "public",
            "SENSITIVITY": "Confidential",
        })
        self.assertEqual(norm3["sensitivity"], "confidential")
        self.assertTrue(conflict3)
        self.assertTrue(warnings3)

        # Unknown sensitivity fails closed to private
        norm4, warnings4, conflict4 = normalize_privacy_metadata({"sensitivity": "top-secret-custom"})
        self.assertEqual(norm4["sensitivity"], "private")
        self.assertTrue(conflict4)
        self.assertTrue(warnings4)

        # Stale pre-fix index rows fail closed at remote_allowed() and advisor_gate()
        stale_row = {"id": "r1", "visibility": "internal", "Remote_Allowed": False}
        self.assertFalse(effective_remote_allowed(stale_row))
        self.assertFalse(remote_allowed(stale_row))

        stale_sens_row = {"id": "r2", "visibility": "public", "Sensitivity": "RESTRICTED"}
        self.assertFalse(effective_remote_allowed(stale_sens_row))
        self.assertFalse(remote_allowed(stale_sens_row))

        store = MemoryStore(self.state, self.vault)
        gate = advisor_gate(store)
        self.assertFalse(gate(stale_row))
        self.assertFalse(gate(stale_sens_row))
        self.assertTrue(gate({"id": "r3", "visibility": "internal", "remote_allowed": True, "sensitivity": "normal"}))

        # Raw note with nested sensitivity is rejected without modifying file
        bad_note = "---\nmetadata:\n  Sensitivity: private\n---\nBody\n"
        with self.assertRaises(ValueError):
            parse(bad_note)

    def test_2_moc_excludes_remote_denied_titles_from_remote_moc(self) -> None:
        from vesper.lint import generate_moc

        notes_dir = self.vault / "knowledge"
        notes_dir.mkdir(parents=True)
        (notes_dir / "public-note.md").write_text(
            '---\n{"title": "Public Architecture", "visibility": "internal"}\n---\nPublic text.\n',
            encoding="utf-8",
        )
        (notes_dir / "local-only.md").write_text(
            '---\n{"title": "Local Secret Roadmap", "visibility": "internal", "remote_allowed": false}\n---\nLocal text.\n',
            encoding="utf-8",
        )

        # Default (remote-accessible) MOC must NOT contain local-only title
        res_remote = generate_moc(self.vault, target_folder="knowledge", moc_filename="MOC.md")
        moc_text = (notes_dir / "MOC.md").read_text(encoding="utf-8")
        self.assertIn("Public Architecture", moc_text)
        self.assertNotIn("Local Secret Roadmap", moc_text)
        self.assertEqual(res_remote["skipped"]["local_only"], 1)

        # Local-only MOC (remote_allowed: false) MAY list local-only title
        local_moc = notes_dir / "LocalMOC.md"
        local_moc.write_text(
            '---\n{"visibility": "internal", "remote_allowed": false}\n---\n'
            '<!-- vesper-moc:start -->\n<!-- vesper-moc:end -->\n',
            encoding="utf-8",
        )
        res_local = generate_moc(self.vault, target_folder="knowledge", moc_filename="LocalMOC.md")
        local_moc_text = local_moc.read_text(encoding="utf-8")
        self.assertIn("Public Architecture", local_moc_text)
        self.assertIn("Local Secret Roadmap", local_moc_text)
        self.assertEqual(res_local["skipped"]["local_only"], 0)

        # Broken .vesper-remote.json fails closed for remote-accessible MOC
        (self.vault / ".vesper-remote.json").write_text("{broken json", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            generate_moc(self.vault, target_folder="knowledge", moc_filename="MOC.md")
        self.assertIn("remote policy", str(ctx.exception))
        # Explicit local-only MOC may still be generated
        res_local_broken = generate_moc(self.vault, target_folder="knowledge", moc_filename="LocalMOC.md")
        self.assertEqual(res_local_broken["skipped"]["local_only"], 0)

    def test_3_secrets_redacts_nfd_turkish_quoted_auth_and_curl_flags(self) -> None:
        from vesper.secrets import redact

        # NFD decomposed Turkish labels
        nfd_sifre = "s\u0327ifre: SuperSecretValue12345"
        nfd_ozel = "o\u0308zel anahtar: 0x" + "a" * 64
        self.assertNotIn("SuperSecretValue12345", redact(nfd_sifre, self.state)[0])
        self.assertNotIn("a" * 64, redact(nfd_ozel, self.state)[0])

        # Quoted Authorization headers (JSON/YAML style)
        quoted_token = '"Authorization": "Token abcdef1234567890"'
        quoted_basic = "'Authorization': 'Basic dXNlcjpwYXNzd29yZDEyMw=='"
        self.assertNotIn("abcdef1234567890", redact(quoted_token, self.state)[0])
        self.assertNotIn("dXNlcjpwYXNzd29yZDEyMw==", redact(quoted_basic, self.state)[0])

        # curl -su, attached -u, --proxy-user
        curl_su = "curl -su alice:MyCurlPass99 https://example.com/api"
        curl_attached = "curl -ubob:AttachedPass88 https://example.com/api"
        curl_proxy = "curl --proxy-user puser:ProxyPass77 https://example.com/api"
        self.assertNotIn("MyCurlPass99", redact(curl_su, self.state)[0])
        self.assertNotIn("AttachedPass88", redact(curl_attached, self.state)[0])
        self.assertNotIn("ProxyPass77", redact(curl_proxy, self.state)[0])

        # Ordinary prose stays untouched (no false positives)
        prose = "Anahtar kelime analizi yaptık. curl --url https://example.com dokümantasyonda geçiyor."
        redacted_prose, count = redact(prose, self.state)
        self.assertEqual(redacted_prose, prose)
        self.assertEqual(count, 0)

    def test_4_duplicate_id_rejected_before_write_and_empty_defaults_safe(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        engine = SyncEngine(self.vault, self.state)
        created = engine.note_create(
            "knowledge/first.md",
            "First note body.",
            {"id": "dup-test-id", "project": "   ", "kind": "", "status": "  ", "updated_at": "", "visibility": "private"},
        )
        self.assertEqual(created["status"], "succeeded")
        first_text = (self.vault / "knowledge/first.md").read_text(encoding="utf-8")
        # Privacy field must NEVER be relaxed; empty optional fields popped safely
        self.assertIn('"visibility": "private"', first_text)
        self.assertNotIn('"project":', first_text)
        self.assertNotIn('"kind":', first_text)

        # note_create with unknown sensitivity reports sensitivity conflict (not 'invalid visibility')
        with self.assertRaises(ValueError) as sens_ctx:
            engine.note_create("knowledge/bad-sens.md", "Bad sens.", {"sensitivity": "bogus"})
        self.assertIn("sensitivity", str(sens_ctx.exception).lower())
        self.assertNotIn("visibility", str(sens_ctx.exception).lower())
        self.assertFalse((self.vault / "knowledge/bad-sens.md").exists())

        # SyncEngine.create_note rejects duplicate ID before writing file
        target = self.vault / "knowledge/second.md"
        with self.assertRaises(ValueError):
            engine.note_create("knowledge/second.md", "Second body.", {"id": "dup-test-id"})
        self.assertFalse(target.exists())

        # notes.edit_note (new file) also rejects duplicate ID before writing file
        target3 = self.vault / "knowledge/third.md"
        with self.assertRaises(ValueError):
            edit_note(engine, {
                "source": "knowledge/third.md",
                "expected_sha256": None,
                "content": '---\n{"id": "dup-test-id"}\n---\nThird body.\n',
            })
        self.assertFalse(target3.exists())

    def test_5_passage_cache_pruned_on_delete_and_privatize(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.core import MemoryStore
        from vesper import passage

        (self.vault / "knowledge").mkdir(parents=True, exist_ok=True)
        note_a = self.vault / "knowledge/alpha.md"
        note_b = self.vault / "knowledge/beta.md"
        note_a.write_text('---\n{"title": "Alpha"}\n---\nAlpha searchable content.\n', encoding="utf-8")
        note_b.write_text('---\n{"title": "Beta"}\n---\nBeta searchable content.\n', encoding="utf-8")

        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        store = MemoryStore(self.state, self.vault)
        passage.warm(store)

        cache_path = self.state / "passages.json"
        self.assertTrue(cache_path.is_file())
        before = json.loads(cache_path.read_text(encoding="utf-8"))["records"]
        self.assertEqual(len(before), 2)

        # Delete note_b and privatize note_a
        note_b.unlink()
        note_a.write_text(
            '---\n{"title": "Alpha", "visibility": "private"}\n---\nAlpha secret content.\n',
            encoding="utf-8",
        )
        engine.sync()
        after = json.loads(cache_path.read_text(encoding="utf-8"))["records"]
        self.assertEqual(len(after), 0)

    def test_6_dedupe_marks_only_full_delivery_and_resends_on_sha_change(self) -> None:
        from vesper import dedupe

        dedupe.save_settings(self.state, True)
        # Truncated record must NOT mark full=True
        rec_trunc = {
            "id": "n1",
            "source_sha256": "sha1",
            "text": "First window text " * 20,
            "text_truncated": True,
        }
        rec_other_window = {
            "id": "n1",
            "source_sha256": "sha1",
            "text": "Completely different section " * 20,
            "text_truncated": False,
        }
        dedupe.record_delivered(self.state, "claude", "sess-1", [rec_trunc])
        novel, dup = dedupe.filter_novel(self.state, "claude", "sess-1", [rec_other_window])
        self.assertEqual(len(novel), 1)
        self.assertEqual(len(dup), 0)

        # Full record marks full=True, suppressing other windows of the same id+sha
        dedupe.record_delivered(self.state, "claude", "sess-1", [rec_other_window])
        rec_third_window = {
            "id": "n1",
            "source_sha256": "sha1",
            "text": "Third section of same revision " * 20,
            "text_truncated": False,
        }
        novel2, dup2 = dedupe.filter_novel(self.state, "claude", "sess-1", [rec_third_window])
        self.assertEqual(len(novel2), 0)
        self.assertEqual(len(dup2), 1)

        # Changed sha256 re-delivers the note
        rec_updated = dict(rec_third_window, source_sha256="sha2")
        novel3, dup3 = dedupe.filter_novel(self.state, "claude", "sess-1", [rec_updated])
        self.assertEqual(len(novel3), 1)
        self.assertEqual(len(dup3), 0)

    def test_7_checkpoint_respects_newest_first_threads_order(self) -> None:
        from vesper.checkpoint import _prepare_threads

        content = (
            "# Threads\n\n"
            "## Active Threads\n\n"
            "### 2026-12-20 Newest existing\n"
            "- 2026-12-20 Latest update\n"
            "- 2026-12-10 Earlier update\n\n"
            "### 2026-12-01 Oldest existing\n"
            "- Old step\n"
        )
        updated, _replayed = _prepare_threads(
            content,
            [
                {"heading": "2026-12-25 Brand new thread", "next_step": "Start here"},
                {"heading": "2026-12-20 Newest existing", "next_step": "2026-12-25 Follow-up step"},
            ],
            "sess-order",
        )
        self.assertIsNotNone(updated)
        self.assertLess(
            updated.index("### 2026-12-25 Brand new thread"),
            updated.index("### 2026-12-20 Newest existing"),
        )
        self.assertLess(
            updated.index("- 2026-12-25 Follow-up step"),
            updated.index("- 2026-12-20 Latest update"),
        )
        # Compaction after newest-first insert preserves the newly inserted top thread
        from vesper.compact import plan as compact_plan
        cp = compact_plan(updated, "Threads.md", 220, "Archive: memory/Archive/Threads-2026-12.md")
        if cp is not None:
            self.assertIn("2026-12-25 Brand new thread", cp["live"])

    def test_8_pycache_isolation_and_permission_checks(self) -> None:
        from vesper.entry import _enable_state_pycache

        old_prefix = getattr(sys, "pycache_prefix", None)
        old_dwb = sys.dont_write_bytecode
        old_env = os.environ.get("VESPER_PYCACHE_DIR")
        try:
            # Isolated safe dir succeeds
            safe_cache = self.tmp / "isolated-cache"
            os.environ["VESPER_PYCACHE_DIR"] = str(safe_cache)
            sys.pycache_prefix = None
            sys.dont_write_bytecode = True
            _enable_state_pycache(str(self.state), str(self.vault))
            self.assertEqual(sys.pycache_prefix, str(safe_cache.resolve()))
            self.assertFalse(sys.dont_write_bytecode)

            # Symlinked dir is rejected fail-closed
            real_dir = self.tmp / "real-target"
            real_dir.mkdir()
            link_dir = self.tmp / "link-cache"
            link_dir.symlink_to(real_dir)
            os.environ["VESPER_PYCACHE_DIR"] = str(link_dir)
            sys.pycache_prefix = None
            sys.dont_write_bytecode = True
            _enable_state_pycache(str(self.state), str(self.vault))
            self.assertIsNone(sys.pycache_prefix)
            self.assertTrue(sys.dont_write_bytecode)

            # Group/world-writable dir is rejected fail-closed (POSIX)
            if hasattr(os, "getuid"):
                open_dir = self.tmp / "world-writable"
                open_dir.mkdir()
                os.chmod(open_dir, 0o777)
                os.environ["VESPER_PYCACHE_DIR"] = str(open_dir)
                sys.pycache_prefix = None
                sys.dont_write_bytecode = True
                _enable_state_pycache(str(self.state), str(self.vault))
                self.assertIsNone(sys.pycache_prefix)
                self.assertTrue(sys.dont_write_bytecode)
        finally:
            sys.pycache_prefix = old_prefix
            sys.dont_write_bytecode = old_dwb
            if old_env is None:
                os.environ.pop("VESPER_PYCACHE_DIR", None)
            else:
                os.environ["VESPER_PYCACHE_DIR"] = old_env

    def test_9_unindexed_duplicate_id_and_existing_note_edit_collision(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        (self.vault / "knowledge").mkdir(parents=True, exist_ok=True)
        (self.vault / "tasks").mkdir(parents=True, exist_ok=True)
        engine = SyncEngine(self.vault, self.state)

        # Unindexed file added directly in Obsidian (not yet synced)
        obs_note = self.vault / "knowledge/obs.md"
        obs_note.write_text('---\n{"id": "obs-unindexed-1", "title": "Obsidian Note"}\n---\nHello.\n', encoding="utf-8")

        # note_create with same ID must fail BEFORE writing second file
        dup_note = self.vault / "knowledge/dup.md"
        with self.assertRaises(ValueError):
            engine.note_create("knowledge/dup.md", "Dup body.", {"id": "obs-unindexed-1"})
        self.assertFalse(dup_note.exists())

        # task_create with same ID must fail BEFORE writing task file
        dup_task = self.vault / "tasks/dup-task.md"
        with self.assertRaises(ValueError):
            engine.task_create("tasks/dup-task.md", "Dup task.", {"id": "obs-unindexed-1", "owner": "kerem", "status": "active"})
        self.assertFalse(dup_task.exists())

        # note_edit (new file) with same ID must fail BEFORE writing
        dup_edit_new = self.vault / "knowledge/dup-new.md"
        with self.assertRaises(ValueError):
            edit_note(engine, {
                "source": "knowledge/dup-new.md",
                "expected_sha256": None,
                "content": '---\n{"id": "obs-unindexed-1"}\n---\nDup new.\n',
            })
        self.assertFalse(dup_edit_new.exists())

        # note_edit (existing file) changing its ID to collide with obs_note must fail BEFORE writing
        engine.note_create("knowledge/other.md", "Other body.", {"id": "other-id"})
        other_read = engine.note_read("knowledge/other.md")
        with self.assertRaises(ValueError):
            edit_note(engine, {
                "source": "knowledge/other.md",
                "expected_sha256": other_read["sha256"],
                "edits": [{"old": '"id": "other-id"', "new": '"id": "obs-unindexed-1"'}],
            })
        self.assertIn('"id": "other-id"', (self.vault / "knowledge/other.md").read_text(encoding="utf-8"))
        # Both obs.md and other.md remain cleanly indexable
        engine.sync()
        with engine.store._connect() as db:
            ids = {row[0] for row in db.execute("SELECT id FROM records")}
        self.assertIn("obs-unindexed-1", ids)
        self.assertIn("other-id", ids)

    def test_10_secret_filter_redacts_all_frontmatter_fields(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.preferences import save as save_prefs

        save_prefs(self.vault, {"secret_filter": True})
        fake_key = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"
        engine = SyncEngine(self.vault, self.state)

        engine.note_create(
            "knowledge/meta-secret.md",
            "Clean body text.",
            {
                "title": f"Safe title",
                "project": "atlas",
                "aliases": [f"alias-{fake_key}"],
                "api_key": fake_key,
                "custom_nested": {"token": fake_key},
            },
        )
        disk_text = (self.vault / "knowledge/meta-secret.md").read_text(encoding="utf-8")
        self.assertNotIn(fake_key, disk_text)
        self.assertIn('"project": "atlas"', disk_text)
        self.assertIn("[REDACTED]", disk_text)

    def test_11_invalid_note_edit_rejected_before_disk_write(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        engine = SyncEngine(self.vault, self.state)
        engine.note_create("knowledge/typed.md", "Typed body.", {"id": "typed-1", "project": "atlas"})
        before_read = engine.note_read("knowledge/typed.md")

        with self.assertRaises(ValueError):
            edit_note(engine, {
                "source": "knowledge/typed.md",
                "expected_sha256": before_read["sha256"],
                "edits": [{"old": '"project": "atlas"', "new": '"project": 123'}],
            })
        # File on disk must be untouched and still indexed
        after_read = engine.note_read("knowledge/typed.md")
        self.assertEqual(after_read["sha256"], before_read["sha256"])
        with engine.store._connect() as db:
            row = db.execute("SELECT id FROM records WHERE id='typed-1'").fetchone()
        self.assertIsNotNone(row)

    def test_12_empty_obsidian_yaml_fields_index_safely(self) -> None:
        from vesper.sync import SyncEngine

        (self.vault / "knowledge").mkdir(parents=True, exist_ok=True)
        empty_yaml = self.vault / "knowledge/obsidian-template.md"
        empty_yaml.write_text(
            "---\n"
            "title: Template Note\n"
            "project:\n"
            "kind:\n"
            "status:\n"
            "updated_at:\n"
            "---\n"
            "Template body content.\n",
            encoding="utf-8",
        )
        engine = SyncEngine(self.vault, self.state)
        res = engine.sync()
        self.assertEqual(res["warnings"], [])
        with engine.store._connect() as db:
            rows = [json.loads(r[0]) for r in db.execute("SELECT payload FROM records")]
        self.assertEqual(len(rows), 1)
        rec = rows[0]
        self.assertEqual(rec["kind"], "note")
        self.assertNotIn("project", rec)
        self.assertNotIn("status", rec)

        # Privacy field with invalid empty/bogus value must still fail closed
        bad_vis = self.vault / "knowledge/bad-privacy.md"
        bad_vis.write_text("---\ntitle: Bad\nvisibility:\n---\nBody.\n", encoding="utf-8")
        res2 = engine.sync()
        self.assertTrue(any(w.get("source") == "knowledge/bad-privacy.md" for w in res2["warnings"]))

    def test_13_dedupe_shared_prefix_longer_than_150_chars(self) -> None:
        from vesper import dedupe

        dedupe.save_settings(self.state, True)
        prefix = "A" * 200
        rec1 = {"id": "long-1", "source_sha256": "shaX", "text": prefix + " FIRST TAIL", "text_truncated": True}
        rec2 = {"id": "long-1", "source_sha256": "shaX", "text": prefix + " SECOND TAIL", "text_truncated": True}
        dedupe.record_delivered(self.state, "claude", "sess-prefix", [rec1])
        novel, dup = dedupe.filter_novel(self.state, "claude", "sess-prefix", [rec2])
        self.assertEqual(len(novel), 1)
        self.assertEqual(len(dup), 0)

    def test_14_deterministic_utc_timestamps_and_idempotency(self) -> None:
        import re
        from vesper.sync import SyncEngine

        ts_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        engine = SyncEngine(self.vault, self.state)

        created = engine.note_create(
            "knowledge/ts-note.md",
            "Timestamped note.",
            {"id": "ts-note-1"},
            idempotency_key="ts-idem-1",
        )
        # Replay with same key succeeds despite time passing
        replayed = engine.note_create(
            "knowledge/ts-note.md",
            "Timestamped note.",
            {"id": "ts-note-1"},
            idempotency_key="ts-idem-1",
        )
        self.assertEqual(created["sha256"], replayed["sha256"])

        with engine.store._connect() as db:
            note_rec = json.loads(db.execute("SELECT payload FROM records WHERE id='ts-note-1'").fetchone()[0])
        self.assertRegex(note_rec["created_at"], ts_re)
        self.assertRegex(note_rec["updated_at"], ts_re)

        task = engine.task_create("tasks/ts-task.md", "Timestamped task.", {"id": "ts-task-1", "owner": "kerem", "status": "active"})
        self.assertRegex(task["created_at"], ts_re)
        self.assertRegex(task["updated_at"], ts_re)

        updated = engine.update_task("ts-task-1", 1, {"status": "done"})
        self.assertRegex(updated["updated_at"], ts_re)
        self.assertEqual(updated["created_at"], task["created_at"])

    def test_15_turkish_search_edge_cases(self) -> None:
        from vesper.core_text import _tokens

        for a, b in (
            ("depodaki", "depo"),
            ("sokaktaki", "sokak"),
            ("adresi", "adres"),
            ("adresini", "adres"),
            ("adresinde", "adres"),
            ("projesi", "proje"),
            ("18.500", "18500"),
            ("18,500", "18500"),
            ("veritabanı", "veri tabanı"),
            ("veritabanında", "veri tabanında"),
        ):
            self.assertEqual(_tokens(a), _tokens(b), f"{a!r} != {b!r}")
        # Decimals stay separate
        self.assertNotEqual(_tokens("3.35"), {"335"})
        self.assertNotEqual(_tokens("18.5"), {"185"})

    def test_16_powershell_encoded_command_decoder(self) -> None:
        import base64
        import re

        script = r"& 'C:\Python\python.exe' 'C:\vault\.claude\scripts\vesper_bridge.py'"
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        raw = f'powershell.exe -NoProfile -EncodedCommand {encoded}'
        decoded = "\n".join(base64.b64decode(m).decode("utf-16-le") for m in re.findall(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", raw))
        self.assertIn("vesper_bridge.py", decoded)

    def test_17_note_create_and_note_edit_reject_bad_dates_and_stamp_timestamps(self) -> None:
        import re
        from vesper.sync import SyncEngine
        from vesper.notes import apply as edit_note

        ts_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        engine = SyncEngine(self.vault, self.state)

        # note_create rejects bad-date before writing
        bad_note = self.vault / "knowledge/bad-date.md"
        with self.assertRaises(ValueError):
            engine.note_create("knowledge/bad-date.md", "Body.", {"id": "bd-1", "updated_at": "bad-date"})
        self.assertFalse(bad_note.exists())

        # note-edit creating a new frontmatter note stamps created_at and updated_at
        edit_note(engine, {
            "source": "knowledge/fm-new.md",
            "expected_sha256": None,
            "content": '---\n{"id": "fm-new-1", "title": "FM New"}\n---\nHello.\n',
        })
        with engine.store._connect() as db:
            fm_rec = json.loads(db.execute("SELECT payload FROM records WHERE id='fm-new-1'").fetchone()[0])
        self.assertRegex(fm_rec["created_at"], ts_re)
        self.assertRegex(fm_rec["updated_at"], ts_re)

        # note-edit creating a plain markdown note without frontmatter stamps created_at and updated_at
        edit_note(engine, {
            "source": "knowledge/plain.md",
            "expected_sha256": None,
            "content": "# Plain note\n\nNo frontmatter here.\n",
        })
        plain_text = (self.vault / "knowledge/plain.md").read_text(encoding="utf-8")
        self.assertTrue(plain_text.startswith("---\n"))
        self.assertIn("created_at:", plain_text)
        self.assertIn("updated_at:", plain_text)

        # note-edit editing an existing frontmatter note updates updated_at automatically
        old_ts = "2020-01-01T00:00:00Z"
        (self.vault / "knowledge/fm-edit.md").write_text(
            f'---\n{{"id": "fm-edit-1", "created_at": "{old_ts}", "updated_at": "{old_ts}"}}\n---\nOld body.\n',
            encoding="utf-8",
        )
        engine.sync()
        before = engine.note_read("knowledge/fm-edit.md")
        edit_note(engine, {
            "source": "knowledge/fm-edit.md",
            "expected_sha256": before["sha256"],
            "edits": [{"old": "Old body.", "new": "New body."}],
        })
        with engine.store._connect() as db:
            edited_rec = json.loads(db.execute("SELECT payload FROM records WHERE id='fm-edit-1'").fetchone()[0])
        self.assertEqual(edited_rec["created_at"], old_ts)
        self.assertRegex(edited_rec["updated_at"], ts_re)
        self.assertNotEqual(edited_rec["updated_at"], old_ts)

        # note-edit changing updated_at to bad-date fails BEFORE writing
        after = engine.note_read("knowledge/fm-edit.md")
        with self.assertRaises(ValueError):
            edit_note(engine, {
                "source": "knowledge/fm-edit.md",
                "expected_sha256": after["sha256"],
                "edits": [{"old": f'"updated_at": "{edited_rec["updated_at"]}"', "new": '"updated_at": "bad-date"'}],
            })
        self.assertEqual(engine.note_read("knowledge/fm-edit.md")["sha256"], after["sha256"])

    def test_18_secret_filter_rejects_secret_keys_and_identity_fields(self) -> None:
        from vesper.sync import SyncEngine
        from vesper.preferences import save as save_prefs

        save_prefs(self.vault, {"secret_filter": True})
        fake_key = "sk-" + "z9y8x7w6v5u4t3s2r1q0p9o8n7m6l5k4"
        engine = SyncEngine(self.vault, self.state)

        # Secret in top-level metadata key name must be rejected before write
        p1 = self.vault / "knowledge/sec-key-top.md"
        with self.assertRaises(ValueError):
            engine.note_create("knowledge/sec-key-top.md", "Clean.", {fake_key: "val"})
        self.assertFalse(p1.exists())

        # Secret in nested metadata key name must be rejected before write
        p2 = self.vault / "knowledge/sec-key-nested.md"
        with self.assertRaises(ValueError):
            engine.note_create("knowledge/sec-key-nested.md", "Clean.", {"facts": {fake_key: "val"}})
        self.assertFalse(p2.exists())

        # Secret in id or project must be rejected (not rewritten to [REDACTED])
        for field in ("id", "project"):
            p = self.vault / f"knowledge/sec-{field}.md"
            with self.assertRaises(ValueError):
                engine.note_create(f"knowledge/sec-{field}.md", "Clean.", {field: fake_key})
            self.assertFalse(p.exists())

    def test_19_note_create_prewrite_validates_rejected_inference(self) -> None:
        from vesper.sync import SyncEngine

        engine = SyncEngine(self.vault, self.state)
        target = self.vault / "knowledge/bad-inference.md"
        with self.assertRaises(ValueError):
            engine.note_create(
                "knowledge/bad-inference.md",
                "Claim without reason.",
                {"id": "inf-bad-1", "kind": "inference", "validity": "rejected"},
            )
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
