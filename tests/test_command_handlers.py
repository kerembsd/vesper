import argparse
import contextlib
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

import vesper
import vesper.cli as cli


@contextlib.contextmanager
def _fake_submodule(name, **attrs):
    mod = types.ModuleType(f"vesper.{name}")
    for key, value in attrs.items():
        setattr(mod, key, value)
    with mock.patch.dict(sys.modules, {f"vesper.{name}": mod}), \
            mock.patch.object(vesper, name, mod, create=True):
        yield mod


class _DummyStore:
    def __init__(self, db):
        self._db = db

    @contextlib.contextmanager
    def _connect(self):
        yield self._db


class CommandHandlersTest(unittest.TestCase):
    def setUp(self):
        self.vault = Path("/tmp/test-vault")
        self.state = Path("/tmp/test-state")

    def test_sync_reports_optional_errors_without_source_data(self):
        sync = mock.Mock()
        sync.sync.return_value = {"status": "succeeded"}
        args = argparse.Namespace(command="sync", passages=True)
        warm = mock.Mock(side_effect=OSError("sensitive note content"))
        with _fake_submodule("search_index", warm=warm), _fake_submodule("passage", warm=warm):
            result = cli._handle_sync(args, object(), sync)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["cache_errors"], {"OSError": 2})
        self.assertNotIn("sensitive", str(result))

    def test_handle_audit_forwards_args_and_returns_result(self):
        expected = {"findings": [{"source": "notes/a.md"}], "count": 1}
        audit_memory = mock.Mock(return_value=expected)
        args = argparse.Namespace(target="notes/a.md", threshold=0.85, min_shared=3, limit=25)

        with mock.patch.object(cli, "_ensure_scripts_path") as ensure_path, \
                _fake_submodule("audit", audit_memory=audit_memory):
            result = cli._handle_audit(args, self.vault, self.state)

        self.assertIs(result, expected)
        ensure_path.assert_called_once_with()
        audit_memory.assert_called_once_with(
            self.vault,
            state=self.state,
            target_file="notes/a.md",
            threshold=0.85,
            min_shared=3,
            limit=25,
        )

    def test_handle_triage_passes_review_health_to_triage(self):
        fake_store = object()
        fake_review = {"status": "ok", "pending": 2}
        fake_reader = mock.Mock()
        fake_reader.review_health.return_value = fake_review
        fake_engine = mock.Mock()
        fake_engine.MemoryStore.return_value = fake_store
        fake_sync_mod = mock.Mock()
        fake_sync_mod.reader.return_value = fake_reader
        triage_fn = mock.Mock(return_value={"stale": [], "review": fake_review})
        args = argparse.Namespace(stale_days=45, digest_days=14)

        with mock.patch.object(cli, "_ensure_scripts_path") as ensure_path, \
                mock.patch.object(cli, "load_engine", return_value=fake_engine), \
                mock.patch.object(cli, "load_sync", return_value=fake_sync_mod), \
                _fake_submodule("triage", triage=triage_fn):
            result = cli._handle_triage(args, self.vault, self.state)

        self.assertEqual(result, {"stale": [], "review": fake_review})
        ensure_path.assert_called_once_with()
        fake_engine.MemoryStore.assert_called_once_with(self.state, self.vault, read_only=True)
        fake_sync_mod.reader.assert_called_once_with(fake_store)
        fake_reader.review_health.assert_called_once_with(source_verified=True)
        triage_fn.assert_called_once_with(
            self.vault,
            state=self.state,
            stale_days=45,
            digest_days=14,
            review=fake_review,
        )

    def test_handle_triage_marks_review_unavailable_on_exception(self):
        fake_engine = mock.Mock()
        fake_engine.MemoryStore.side_effect = OSError("database unreadable")
        triage_fn = mock.Mock(return_value={"status": "ok"})
        args = argparse.Namespace(stale_days=30, digest_days=7)

        with mock.patch.object(cli, "_ensure_scripts_path"), \
                mock.patch.object(cli, "load_engine", return_value=fake_engine), \
                _fake_submodule("triage", triage=triage_fn):
            result = cli._handle_triage(args, self.vault, self.state)

        self.assertEqual(result, {"status": "ok"})
        triage_fn.assert_called_once_with(
            self.vault,
            state=self.state,
            stale_days=30,
            digest_days=7,
            review={"status": "unavailable", "error": "OSError"},
        )

    def test_handle_journey_validates_months_bounds(self):
        sync = mock.Mock()
        store = _DummyStore(object())
        engine = mock.Mock()

        for bad_months in (0, 121):
            args = argparse.Namespace(months=bad_months, details=False, write=False)
            with self.assertRaisesRegex(ValueError, "journey months must be 1..120"):
                cli._handle_journey(args, self.vault, self.state, store, sync, engine)

        sync.sync.assert_not_called()

    def test_handle_journey_blocks_on_source_sync_conflicts(self):
        sync = mock.Mock()
        sync.sync.return_value = {
            "status": "conflict",
            "conflicts": [{"kind": "source_conflict", "source": "notes/a.md"}],
        }
        store = _DummyStore(object())
        engine = mock.Mock()
        collect_journey = mock.Mock()
        args = argparse.Namespace(months=6, details=False, write=False)

        with _fake_submodule("projections", is_receipt_view_conflict=lambda c: c.get("kind") == "view"), \
                _fake_submodule("journey", collect_journey=collect_journey):
            with self.assertRaisesRegex(RuntimeError, "Journey blocked: source sync conflict"):
                cli._handle_journey(args, self.vault, self.state, store, sync, engine)

        sync.sync.assert_called_once_with(index_only=True)
        collect_journey.assert_not_called()

    def test_handle_journey_collects_and_attaches_view_conflicts(self):
        db = object()
        store = _DummyStore(db)
        view_conflict = {"kind": "view", "path": "receipts/view.md"}
        sync = mock.Mock()
        sync.sync.return_value = {"status": "ok", "conflicts": [view_conflict]}
        engine = mock.Mock()
        collect_journey = mock.Mock(return_value={"months": 6, "entries": []})
        args = argparse.Namespace(months=6, details=True, write=False)

        with mock.patch.object(cli, "_ensure_scripts_path") as ensure_path, \
                _fake_submodule("projections", is_receipt_view_conflict=lambda c: c.get("kind") == "view"), \
                _fake_submodule("journey", collect_journey=collect_journey):
            result = cli._handle_journey(args, self.vault, self.state, store, sync, engine)

        ensure_path.assert_called_once_with()
        collect_journey.assert_called_once_with(
            self.vault, self.state, store, db, months=6, details=True, publication=False
        )
        self.assertEqual(result, {"months": 6, "entries": [], "view_conflicts": [view_conflict]})

    def test_handle_journey_degraded_filters_and_truncates_warnings(self):
        store = _DummyStore(object())
        sync = mock.Mock()
        sync.sync.return_value = {"status": "degraded", "warnings": [{"kind": "raw"}]}
        raw_warnings = [{"kind": f"warn_{i}", "source": f"allowed/{i}.md"} for i in range(22)]
        raw_warnings.append({"kind": "hidden", "source": "private/secret.md"})
        engine = mock.Mock()
        engine.agent_sync_warnings.return_value = (raw_warnings, 1)
        collect_journey = mock.Mock(return_value={"entries": []})
        source_filter = mock.Mock(return_value=lambda src: src.startswith("allowed/"))
        args = argparse.Namespace(months=None, details=False, write=False)

        with mock.patch.object(cli, "_ensure_scripts_path"), \
                _fake_submodule("projections", is_receipt_view_conflict=lambda c: False), \
                _fake_submodule("journey", collect_journey=collect_journey, source_filter=source_filter):
            result = cli._handle_journey(args, self.vault, self.state, store, sync, engine)

        self.assertTrue(result["partial"])
        self.assertEqual(result["source_sync"]["status"], "degraded")
        self.assertEqual(result["source_sync"]["warning_count"], 22)
        self.assertTrue(result["source_sync"]["truncated"])
        self.assertEqual(len(result["source_sync"]["warnings"]), 20)
        self.assertEqual(result["source_sync"]["warnings"][0], {"kind": "warn_0"})
        self.assertEqual(result["source_sync"]["warnings"][-1], {"kind": "warn_19"})

    def test_handle_journey_write_publishes_and_marks_not_read_only(self):
        store = _DummyStore(object())
        sync = mock.Mock()
        sync.sync.return_value = {"status": "ok"}
        engine = mock.Mock()
        collect_journey = mock.Mock(return_value={"entries": ["a"]})
        write_journey = mock.Mock(return_value={"path": "journey.md"})
        args = argparse.Namespace(months=3, details=False, write=True)

        with mock.patch.object(cli, "_ensure_scripts_path"), \
                _fake_submodule("projections", is_receipt_view_conflict=lambda c: False), \
                _fake_submodule("journey", collect_journey=collect_journey, write_journey=write_journey):
            result = cli._handle_journey(args, self.vault, self.state, store, sync, engine)

        write_journey.assert_called_once_with(self.vault, self.state, result)
        self.assertEqual(result["publication"], {"path": "journey.md"})
        self.assertFalse(result["read_only"])

    def test_handle_journey_write_rejects_partial_sync(self):
        store = _DummyStore(object())
        sync = mock.Mock()
        sync.sync.return_value = {"status": "degraded", "warnings": [{"kind": "parse"}]}
        engine = mock.Mock()
        engine.agent_sync_warnings.return_value = ([{"kind": "parse", "source": "notes/a.md"}], 0)
        collect_journey = mock.Mock(return_value={"entries": []})
        write_journey = mock.Mock()
        args = argparse.Namespace(months=3, details=False, write=True)

        with mock.patch.object(cli, "_ensure_scripts_path"), \
                _fake_submodule("projections", is_receipt_view_conflict=lambda c: False), \
                _fake_submodule(
                    "journey",
                    collect_journey=collect_journey,
                    source_filter=mock.Mock(return_value=lambda src: True),
                    write_journey=write_journey,
                ):
            with self.assertRaisesRegex(ValueError, "Journey publication requires a successful source sync"):
                cli._handle_journey(args, self.vault, self.state, store, sync, engine)

        write_journey.assert_not_called()


if __name__ == "__main__":
    unittest.main()
