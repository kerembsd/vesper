import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import vesper.core as core_mod
from vesper.core_text import _json, pack_context, pack_list_context
from vesper.fastpath import (
    VAULT_SIG_FILE,
    save_vault_signature,
    vault_is_clean,
    vault_signature,
)


def _write_note(vault: Path, rel: str, text: str) -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _make_record(rec_id: str, rel: str, title: str, text: str, sha: str, score: float) -> dict:
    return {
        "id": rec_id,
        "source": rel,
        "title": title,
        "kind": "note",
        "score": score,
        "text": text,
        "source_sha256": sha,
    }


class TestDeliveryFreshness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.vault = root / "vault"
        self.state = root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.core = core_mod.MemoryStore(self.state, self.vault)

    def tearDown(self):
        self._tmp.cleanup()

    def test_list_mode_fresh_preserves_shape_and_omits_sha(self):
        sha_a = _write_note(self.vault, "alpha.md", "Alpha note body.")
        sha_b = _write_note(self.vault, "beta.md", "Beta note body.")
        records = [
            _make_record("note-1", "alpha.md", "Alpha", "Alpha note body.", sha_a, 0.91),
            _make_record("note-2", "beta.md", "Beta", "Beta note body.", sha_b, 0.72),
        ]
        packed = pack_list_context(records, limit=10, budget_chars=8000, query="note")
        before_dict = dict(packed)
        before_sources = packed.sources

        res = self.core._verify_delivered(packed)

        self.assertEqual(dict(res), before_dict)
        self.assertEqual(res.sources, before_sources)
        self.assertNotIn("citations", res)
        self.assertTrue(res["list_mode"])
        for row in res["records"]:
            self.assertNotIn("source_sha256", row)

    def test_list_mode_edit_after_pack_partial_stale(self):
        sha_a = _write_note(self.vault, "alpha.md", "Alpha note body.")
        sha_b = _write_note(self.vault, "beta.md", "Beta note body.")
        records = [
            _make_record("note-1", "alpha.md", "Alpha", "Alpha note body.", sha_a, 0.91),
            _make_record("note-2", "beta.md", "Beta", "Beta note body.", sha_b, 0.72),
        ]
        packed = pack_list_context(records, limit=10, budget_chars=8000, query="note")
        self.assertNotIn("source_sha256", packed["records"][0])
        self.assertNotIn("source_sha256", packed["records"][1])

        _write_note(self.vault, "beta.md", "Beta note body edited after pack.")
        res = self.core._verify_delivered(packed)

        self.assertEqual([r["id"] for r in res["records"]], ["note-1"])
        self.assertNotIn("source_sha256", res["records"][0])
        self.assertNotIn("citations", res)
        self.assertTrue(res["list_mode"])
        self.assertFalse(res["abstained"])
        self.assertEqual(res["stale_count"], 1)
        self.assertEqual(res["used_chars"], len(_json(res["records"][0])))
        self.assertEqual(res["truncated"], bool(res["records"][0].get("text_truncated")))
        self.assertEqual(len(res.sources), 1)
        self.assertEqual(res.sources[0]["id"], "note-1")

    def test_list_mode_edit_after_pack_all_stale(self):
        sha_a = _write_note(self.vault, "alpha.md", "Alpha note body.")
        sha_b = _write_note(self.vault, "beta.md", "Beta note body.")
        records = [
            _make_record("note-1", "alpha.md", "Alpha", "Alpha note body.", sha_a, 0.91),
            _make_record("note-2", "beta.md", "Beta", "Beta note body.", sha_b, 0.72),
        ]
        packed = pack_list_context(records, limit=10, budget_chars=8000, query="note")

        _write_note(self.vault, "alpha.md", "Alpha changed.")
        (self.vault / "beta.md").unlink()
        res = self.core._verify_delivered(packed)

        self.assertEqual(res["records"], [])
        self.assertTrue(res["abstained"])
        self.assertEqual(res["stale_count"], 2)
        self.assertEqual(res["used_chars"], 0)
        self.assertFalse(res["truncated"])
        self.assertEqual(res.sources, ())
        self.assertNotIn("citations", res)
        self.assertTrue(res["list_mode"])

    def test_list_mode_identity_mismatch_and_missing_sources_fail_closed(self):
        sha_a = _write_note(self.vault, "alpha.md", "Shared body.")
        sha_b = _write_note(self.vault, "beta.md", "Shared body.")
        rec_a = _make_record("note-1", "alpha.md", "Alpha", "Shared body.", sha_a, 0.9)

        packed_wrong_id = pack_list_context([rec_a], limit=10, budget_chars=8000)
        packed_wrong_id.sources = (
            _make_record("note-other", "alpha.md", "Other", "Shared body.", sha_a, 0.9),
        )
        res_id = self.core._verify_delivered(packed_wrong_id)
        self.assertEqual(res_id["records"], [])
        self.assertTrue(res_id["abstained"])
        self.assertEqual(res_id["stale_count"], 1)

        packed_wrong_src = pack_list_context([rec_a], limit=10, budget_chars=8000)
        packed_wrong_src.sources = (
            _make_record("note-1", "beta.md", "Alpha", "Shared body.", sha_b, 0.9),
        )
        res_src = self.core._verify_delivered(packed_wrong_src)
        self.assertEqual(res_src["records"], [])
        self.assertTrue(res_src["abstained"])
        self.assertEqual(res_src["stale_count"], 1)

        packed_no_sources = pack_list_context([rec_a], limit=10, budget_chars=8000)
        packed_no_sources.sources = None
        res_none = self.core._verify_delivered(packed_no_sources)
        self.assertEqual(res_none["records"], [])
        self.assertTrue(res_none["abstained"])
        self.assertEqual(res_none["stale_count"], 1)

    def test_normal_mode_edit_after_pack_partial_stale_metadata_consistent(self):
        sha_a = _write_note(self.vault, "alpha.md", "Alpha note body.")
        sha_b = _write_note(self.vault, "beta.md", "Beta note body.")
        records = [
            _make_record("note-1", "alpha.md", "Alpha", "Alpha note body.", sha_a, 0.95),
            _make_record("note-2", "beta.md", "Beta", "Beta note body.", sha_b, 0.65),
        ]
        packed = pack_context(records, 5, 8000, 0, query="note", scores=(0.95, 0.65))
        packed.wider = {
            "note-1": {"id": "note-1", "text": "Wider alpha."},
            "note-2": {"id": "note-2", "text": "Wider beta."},
        }
        packed.extensions = {
            "note-1": [{"id": "note-1", "text": "Ext alpha."}],
            "note-2": [{"id": "note-2", "text": "Ext beta."}],
        }
        packed.evidence = {
            "note-1": {"matched": ["alpha"]},
            "note-2": {"matched": ["beta"]},
        }

        _write_note(self.vault, "beta.md", "Beta edited after pack.")
        res = self.core._verify_delivered(packed)

        self.assertEqual([r["id"] for r in res["records"]], ["note-1"])
        self.assertEqual(len(res["citations"]), 1)
        self.assertFalse(res["abstained"])
        self.assertEqual(res["stale_count"], 1)
        expected_used = len(_json(res["records"][0])) + len(_json(res["citations"][0]))
        self.assertEqual(res["used_chars"], expected_used)
        self.assertEqual(len(res.sources), 1)
        self.assertEqual(res.sources[0]["id"], "note-1")
        self.assertEqual(res.scores, (0.95,))
        self.assertEqual(res.wider, {"note-1": {"id": "note-1", "text": "Wider alpha."}})
        self.assertEqual(res.extensions, {"note-1": [{"id": "note-1", "text": "Ext alpha."}]})
        self.assertEqual(res.evidence, {"note-1": {"matched": ["alpha"]}})

    def test_normal_mode_edit_after_pack_all_stale_abstains_and_clears_metadata(self):
        sha_a = _write_note(self.vault, "alpha.md", "Alpha note body.")
        sha_b = _write_note(self.vault, "beta.md", "Beta note body.")
        records = [
            _make_record("note-1", "alpha.md", "Alpha", "Alpha note body.", sha_a, 0.95),
            _make_record("note-2", "beta.md", "Beta", "Beta note body.", sha_b, 0.65),
        ]
        packed = pack_context(records, 5, 8000, 0, query="note", scores=(0.95, 0.65))
        packed.wider = {
            "note-1": {"id": "note-1", "text": "Wider alpha."},
            "note-2": {"id": "note-2", "text": "Wider beta."},
        }
        packed.extensions = {
            "note-1": [{"id": "note-1", "text": "Ext alpha."}],
            "note-2": [{"id": "note-2", "text": "Ext beta."}],
        }
        packed.evidence = {"note-1": {"matched": ["alpha"]}, "note-2": {"matched": ["beta"]}}

        _write_note(self.vault, "alpha.md", "Alpha edited.")
        _write_note(self.vault, "beta.md", "Beta edited.")
        res = self.core._verify_delivered(packed)

        self.assertEqual(res["records"], [])
        self.assertEqual(res["citations"], [])
        self.assertTrue(res["abstained"])
        self.assertEqual(res["stale_count"], 2)
        self.assertEqual(res["used_chars"], 0)
        self.assertFalse(res["truncated"])
        self.assertEqual(res.sources, ())
        self.assertEqual(res.scores, ())
        self.assertEqual(res.wider, {})
        self.assertEqual(res.extensions, {})
        self.assertEqual(res.evidence, {})


class TestFastpathSignatureAndIOErrors(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.vault = root / "vault"
        self.state = root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        (self.state / "memory.sqlite3").write_bytes(b"sqlite")

    def tearDown(self):
        self._tmp.cleanup()

    def test_uppercase_and_mixed_case_md_inplace_edits_detected(self):
        upper = self.vault / "README.MD"
        mixed = self.vault / "Notes.Md"
        upper.write_text("hello world\n", encoding="utf-8")
        mixed.write_text("alpha beta\n", encoding="utf-8")

        sig = vault_signature(self.vault, self.state)
        self.assertEqual(sig["md_count"], 2)
        self.assertTrue(save_vault_signature(self.vault, self.state))
        self.assertTrue(vault_is_clean(self.vault, self.state))

        # In-place edit on uppercase .MD (same size, bumped mtime_ns)
        st_before = upper.stat()
        with upper.open("r+b") as fh:
            fh.write(b"HELLO world\n")
        os.utime(upper, ns=(st_before.st_atime_ns, st_before.st_mtime_ns + 1_000_000_000))
        self.assertFalse(vault_is_clean(self.vault, self.state))

        self.assertTrue(save_vault_signature(self.vault, self.state))
        self.assertTrue(vault_is_clean(self.vault, self.state))

        # In-place edit on mixed-case .Md (same size, bumped mtime_ns)
        st_mixed = mixed.stat()
        with mixed.open("r+b") as fh:
            fh.write(b"ALPHA beta\n")
        os.utime(mixed, ns=(st_mixed.st_atime_ns, st_mixed.st_mtime_ns + 1_000_000_000))
        self.assertFalse(vault_is_clean(self.vault, self.state))

    def test_atomic_replacements_with_preserved_timestamp(self):
        from vesper.sync import SyncEngine
        state = self.state / "indexed"
        engine = SyncEngine(self.vault, state)
        for suffix in ("md", "MD", "Md"):
            with self.subTest(suffix=suffix):
                path = self.vault / ("decision." + suffix)
                path.write_text("alpha", encoding="utf-8")
                engine.sync()
                self.assertTrue(save_vault_signature(self.vault, state))
                self.assertEqual(len(engine.store._eligible()[0]), 1)
                old = path.stat()
                replacement = self.vault / "new.tmp"
                replacement.write_text("bravo", encoding="utf-8")
                os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
                replacement.replace(path)
                self.assertFalse(vault_is_clean(self.vault, state))
                self.assertEqual(engine.store._eligible()[0], [])
                path.unlink()

    def test_edit_between_scan_and_signature(self):
        from vesper.sync import SyncEngine
        state = self.state / 'real'
        path = self.vault / "decision.MD"
        path.write_text("alpha", encoding="utf-8")
        engine = SyncEngine(self.vault, state)
        engine.sync()
        with mock.patch.object(engine, "_refresh_homepages",
                               side_effect=lambda result: path.write_text("bravo", encoding="utf-8")):
            self.assertEqual(engine.sync()["status"], "succeeded")
        self.assertFalse(vault_is_clean(self.vault, state))
        engine.sync()
        self.assertIn("bravo", engine.store._records()[0]["text"])
        self.assertTrue(vault_is_clean(self.vault, state))

    def test_io_errors_fail_closed_on_scandir_and_save_invalidates_sig(self):
        (self.vault / "note.md").write_text("body\n", encoding="utf-8")
        self.assertTrue(save_vault_signature(self.vault, self.state))
        self.assertTrue(vault_is_clean(self.vault, self.state))
        sig_path = self.state / VAULT_SIG_FILE
        self.assertTrue(sig_path.is_file())

        with mock.patch("vesper.fastpath.os.scandir", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                vault_signature(self.vault, self.state)
            self.assertFalse(vault_is_clean(self.vault, self.state))
            self.assertFalse(save_vault_signature(self.vault, self.state))

        self.assertFalse(sig_path.exists())
        self.assertFalse(vault_is_clean(self.vault, self.state))

    def test_io_error_on_config_lstat_fails_closed(self):
        (self.vault / "note.md").write_text("body\n", encoding="utf-8")
        self.assertTrue(save_vault_signature(self.vault, self.state))
        self.assertTrue(vault_is_clean(self.vault, self.state))
        sig_path = self.state / VAULT_SIG_FILE

        real_lstat = os.lstat

        def flaky_lstat(path, *args, **kwargs):
            if os.fspath(path).endswith(".vesper-preferences.json"):
                raise PermissionError("config unreadable")
            return real_lstat(path, *args, **kwargs)

        with mock.patch("vesper.fastpath.os.lstat", side_effect=flaky_lstat):
            with self.assertRaises(PermissionError):
                vault_signature(self.vault, self.state)
            self.assertFalse(vault_is_clean(self.vault, self.state))
            self.assertFalse(save_vault_signature(self.vault, self.state))

        self.assertFalse(sig_path.exists())
        self.assertFalse(vault_is_clean(self.vault, self.state))

    def test_io_error_during_atomic_save_invalidates_stale_signature(self):
        (self.vault / "note.md").write_text("body\n", encoding="utf-8")
        self.assertTrue(save_vault_signature(self.vault, self.state))
        self.assertTrue(vault_is_clean(self.vault, self.state))
        sig_path = self.state / VAULT_SIG_FILE

        with mock.patch("vesper.fastpath.os.replace", side_effect=OSError("disk full")):
            self.assertFalse(save_vault_signature(self.vault, self.state))

        self.assertFalse(sig_path.exists())
        self.assertFalse(vault_is_clean(self.vault, self.state))
        self.assertEqual(list(self.state.glob(".vesper-fp-*")), [])


if __name__ == "__main__":
    unittest.main()
