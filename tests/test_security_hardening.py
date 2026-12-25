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


if __name__ == "__main__":
    unittest.main()
