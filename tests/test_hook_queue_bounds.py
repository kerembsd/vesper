import contextlib
import errno
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import vesper.hook_impl as hook_impl


def _make_stat(mode, mtime):
    return os.stat_result((mode, 0, 0, 1, 0, 0, 16, mtime, mtime, mtime))


class _FakeEntry:
    def __init__(self, name, st=None, err=None):
        self.name = name
        self._st = st
        self._err = err
        self.stat_calls = 0
        self.follow_symlinks_seen = []

    def stat(self, *, follow_symlinks=True):
        self.stat_calls += 1
        self.follow_symlinks_seen.append(follow_symlinks)
        if self._err is not None:
            raise self._err
        return self._st


class _FakeScandir:
    def __init__(self, entries):
        self._entries = entries

    def __enter__(self):
        return iter(self._entries)

    def __exit__(self, exc_type, exc, tb):
        return False


class TestHookQueueBounds(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.vault = root / "vault"
        self.state = root / "state"
        self.vault.mkdir()
        (self.state / "hook-queue").mkdir(parents=True)
        (self.state / "hook-done").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _write_queue_item(self, name, mtime, content=None):
        path = self.state / "hook-queue" / name
        path.write_text(json.dumps(content or {"event": "UserPromptSubmit", "at": mtime}), encoding="utf-8")
        os.utime(path, (mtime, mtime))
        return path

    def _clean_env(self):
        env = dict(os.environ)
        env.pop("VESPER_NO_SPAWN", None)
        return mock.patch.dict(os.environ, env, clear=True)

    def test_clean_prompt_within_bounds_skips_worker(self):
        now = 1_700_000_000.0
        for i in range(hook_impl.FAST_CLEAN_QUEUE_MAX_COUNT - 1):
            self._write_queue_item(f"item-{i:02d}.json", now - 5.0)

        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=True), \
             mock.patch("vesper.fastpath.vault_is_clean", return_value=True), \
             mock.patch.object(hook_impl.subprocess, "Popen") as popen:
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {}, now=now
            )

        popen.assert_not_called()
        self.assertIsNone(launch.process)
        self.assertFalse(launch.disabled)
        self.assertTrue(launch.due)
        self.assertTrue(launch.fast_clean)
        self.assertFalse(launch.queue_flush)
        self.assertIsNone(launch.sync_note)

    def test_clean_prompt_at_count_bound_launches_worker_nonblocking(self):
        now = 1_700_000_000.0
        for i in range(hook_impl.FAST_CLEAN_QUEUE_MAX_COUNT):
            self._write_queue_item(f"item-{i:02d}.json", now - 2.0)

        fake_proc = mock.MagicMock()
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=True), \
             mock.patch("vesper.fastpath.vault_is_clean", return_value=True), \
             mock.patch.object(hook_impl.subprocess, "Popen", return_value=fake_proc) as popen, \
             mock.patch.object(hook_impl, "_detach_child") as detach:
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {}, now=now
            )
            pending, sync_note = hook_impl._await_prompt_worker(
                launch.process, fast_clean=launch.fast_clean,
                started=time.monotonic(), sync_note=launch.sync_note,
            )

        popen.assert_called_once()
        cmd = popen.call_args.args[0]
        self.assertIn("--worker", cmd)
        self.assertNotIn("--maintenance", cmd)
        self.assertIn(str(self.vault), cmd)
        self.assertIn(str(self.state), cmd)
        self.assertIs(launch.process, fake_proc)
        self.assertTrue(launch.fast_clean)
        self.assertTrue(launch.queue_flush)
        self.assertFalse(pending)
        self.assertIsNone(sync_note)
        fake_proc.wait.assert_not_called()
        detach.assert_called_once_with(fake_proc)

    def test_clean_prompt_age_bound_triggers_flush_for_single_stale_item(self):
        now = 1_700_000_000.0
        item = self._write_queue_item("single.json", now - hook_impl.FAST_CLEAN_QUEUE_MAX_AGE + 1.0)

        fake_proc = mock.MagicMock()
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=True), \
             mock.patch("vesper.fastpath.vault_is_clean", return_value=True), \
             mock.patch.object(hook_impl.subprocess, "Popen", return_value=fake_proc) as popen:
            under = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {}, now=now
            )
            self.assertIsNone(under.process)
            self.assertFalse(under.queue_flush)
            popen.assert_not_called()

            # Future mtime (clock skew) must not trigger age bound.
            os.utime(item, (now + 120.0, now + 120.0))
            skewed = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {}, now=now
            )
            self.assertIsNone(skewed.process)
            self.assertFalse(skewed.queue_flush)
            popen.assert_not_called()

            # Exactly at age bound triggers async worker flush.
            stale = now - hook_impl.FAST_CLEAN_QUEUE_MAX_AGE
            os.utime(item, (stale, stale))
            over = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {}, now=now
            )
            self.assertIs(over.process, fake_proc)
            self.assertTrue(over.fast_clean)
            self.assertTrue(over.queue_flush)
            popen.assert_called_once()

    def test_cheap_check_only_runs_for_due_fast_clean_prompts(self):
        now = 1_700_000_000.0
        for i in range(hook_impl.FAST_CLEAN_QUEUE_MAX_COUNT + 2):
            self._write_queue_item(f"old-{i:02d}.json", now - hook_impl.FAST_CLEAN_QUEUE_MAX_AGE - 60.0)

        # Disabled via VESPER_NO_SPAWN=1
        with mock.patch.dict(os.environ, {"VESPER_NO_SPAWN": "1"}), \
             mock.patch.object(hook_impl, "claim_check") as claim, \
             mock.patch.object(hook_impl, "_queue_flush_needed") as qcheck, \
             mock.patch.object(hook_impl.subprocess, "Popen") as popen:
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {}, now=now
            )
        self.assertTrue(launch.disabled)
        self.assertFalse(launch.due)
        self.assertIsNone(launch.process)
        claim.assert_not_called()
        qcheck.assert_not_called()
        popen.assert_not_called()

        # Prior sync_note (e.g., refused queue write)
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check") as claim, \
             mock.patch.object(hook_impl, "_queue_flush_needed") as qcheck, \
             mock.patch.object(hook_impl.subprocess, "Popen") as popen:
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {},
                sync_note=hook_impl.STATE_WRITE_REFUSED_NOTE, now=now,
            )
        self.assertFalse(launch.due)
        self.assertEqual(launch.sync_note, hook_impl.STATE_WRITE_REFUSED_NOTE)
        claim.assert_not_called()
        qcheck.assert_not_called()
        popen.assert_not_called()

        # Cadence deferred
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=False), \
             mock.patch.object(hook_impl, "_queue_flush_needed") as qcheck, \
             mock.patch.object(hook_impl.subprocess, "Popen") as popen:
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {}, now=now
            )
        self.assertFalse(launch.due)
        self.assertFalse(launch.refused)
        self.assertIn("deferred", launch.skip_notice)
        self.assertEqual(launch.skip_hint, "")
        qcheck.assert_not_called()
        popen.assert_not_called()

        # Cadence refused
        def _refuse(_state, _settings, _event, skip_reason=None):
            if skip_reason is not None:
                skip_reason.append(hook_impl.SKIP_REFUSED)
            return False

        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", side_effect=_refuse), \
             mock.patch.object(hook_impl, "_queue_flush_needed") as qcheck, \
             mock.patch.object(hook_impl.subprocess, "Popen") as popen:
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {}, now=now
            )
        self.assertFalse(launch.due)
        self.assertTrue(launch.refused)
        self.assertIn("skipped", launch.skip_notice)
        self.assertNotEqual(launch.skip_hint, "")
        qcheck.assert_not_called()
        popen.assert_not_called()

        # Dirty UserPromptSubmit (fast_clean=False)
        fake_proc = mock.MagicMock()
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=True), \
             mock.patch("vesper.fastpath.vault_is_clean", return_value=False), \
             mock.patch.object(hook_impl, "_queue_flush_needed") as qcheck, \
             mock.patch.object(hook_impl.subprocess, "Popen", return_value=fake_proc) as popen:
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {}, now=now
            )
        self.assertIs(launch.process, fake_proc)
        self.assertFalse(launch.fast_clean)
        self.assertFalse(launch.queue_flush)
        qcheck.assert_not_called()
        self.assertNotIn("--maintenance", popen.call_args.args[0])

        # Clean SessionStart always spawns without queue check
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=True), \
             mock.patch("vesper.fastpath.vault_is_clean", return_value=True), \
             mock.patch.object(hook_impl, "_queue_flush_needed") as qcheck, \
             mock.patch.object(hook_impl.subprocess, "Popen", return_value=fake_proc) as popen:
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "SessionStart", {}, now=now
            )
        self.assertIs(launch.process, fake_proc)
        self.assertTrue(launch.fast_clean)
        self.assertFalse(launch.queue_flush)
        qcheck.assert_not_called()
        self.assertNotIn("--maintenance", popen.call_args.args[0])

        # Maintenance events (Stop / PostToolUse) append --maintenance and skip vault_is_clean + queue check
        for ev in ("Stop", "PostToolUse"):
            with self._clean_env(), \
                 mock.patch.object(hook_impl, "claim_check", return_value=True), \
                 mock.patch("vesper.fastpath.vault_is_clean") as clean_fn, \
                 mock.patch.object(hook_impl, "_queue_flush_needed") as qcheck, \
                 mock.patch.object(hook_impl.subprocess, "Popen", return_value=fake_proc) as popen:
                launch = hook_impl._select_and_launch_worker(
                    self.vault, self.state, "claude", ev, {}, now=now
                )
            self.assertIs(launch.process, fake_proc)
            self.assertFalse(launch.fast_clean)
            clean_fn.assert_not_called()
            qcheck.assert_not_called()
            self.assertIn("--maintenance", popen.call_args.args[0])

    def test_queue_check_early_exit_and_entry_filtering(self):
        now = 1_700_000_000.0
        reg = _make_stat(stat.S_IFREG | 0o644, now - 1.0)
        lnk = _make_stat(stat.S_IFLNK | 0o777, now - 10_000.0)
        subdir = _make_stat(stat.S_IFDIR | 0o755, now - 10_000.0)

        tmp_entries = [_FakeEntry(f"atomic-{i}.tmp", reg) for i in range(4)]
        non_reg = [_FakeEntry("link.json", lnk), _FakeEntry("dir.json", subdir)]
        reg_entries = [_FakeEntry(f"evt-{i}.json", reg) for i in range(30)]
        all_entries = tmp_entries + non_reg + reg_entries

        with mock.patch.object(hook_impl.os, "scandir", return_value=_FakeScandir(all_entries)):
            needed = hook_impl._queue_flush_needed(self.state, max_count=5, max_age=300.0, now=now)

        self.assertTrue(needed)
        for entry in tmp_entries:
            self.assertEqual(entry.stat_calls, 0)
        for entry in non_reg:
            self.assertEqual(entry.stat_calls, 1)
            self.assertEqual(entry.follow_symlinks_seen, [False])
        # Stopped as soon as 5 regular .json files were counted.
        statted_regular = sum(e.stat_calls for e in reg_entries)
        self.assertEqual(statted_regular, 5)

    def test_concurrent_worker_vanishing_entries_and_redrained_queue(self):
        now = 1_700_000_000.0
        reg = _make_stat(stat.S_IFREG | 0o644, now - 1.0)
        vanished = [_FakeEntry(f"gone-{i}.json", err=FileNotFoundError()) for i in range(10)]
        remaining = [_FakeEntry(f"live-{i}.json", reg) for i in range(2)]

        err_buf, out_buf = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err_buf), contextlib.redirect_stdout(out_buf), \
             mock.patch.object(hook_impl.os, "scandir", return_value=_FakeScandir(vanished + remaining)):
            needed = hook_impl._queue_flush_needed(self.state, max_count=5, max_age=300.0, now=now)

        self.assertFalse(needed)
        self.assertEqual(err_buf.getvalue(), "")
        self.assertEqual(out_buf.getvalue(), "")

        # Once a concurrent worker drains the queue, a subsequent clean prompt skips launching again.
        for i in range(4):
            self._write_queue_item(f"q-{i}.json", now - 1.0)
        fake_proc = mock.MagicMock()
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=True), \
             mock.patch("vesper.fastpath.vault_is_clean", return_value=True), \
             mock.patch.object(hook_impl.subprocess, "Popen", return_value=fake_proc) as popen:
            first = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {},
                max_count=4, max_age=300.0, now=now,
            )
            self.assertTrue(first.queue_flush)
            self.assertEqual(popen.call_count, 1)

            # Simulate concurrent worker draining all queued files before next prompt.
            for p in (self.state / "hook-queue").glob("*.json"):
                p.unlink()
            self._write_queue_item("next-prompt.json", now)

            second = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {},
                max_count=4, max_age=300.0, now=now,
            )
            self.assertFalse(second.queue_flush)
            self.assertIsNone(second.process)
            self.assertEqual(popen.call_count, 1)

    def test_queue_check_failure_diagnostics_safe_and_nonfatal(self):
        now = 1_700_000_000.0

        # Missing hook-queue directory returns False silently.
        missing_state = Path(self._tmp.name) / "missing-state"
        err_buf, out_buf = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err_buf), contextlib.redirect_stdout(out_buf):
            self.assertFalse(hook_impl._queue_flush_needed(missing_state, now=now))
        self.assertEqual(err_buf.getvalue(), "")
        self.assertEqual(out_buf.getvalue(), "")

        # Symlinked hook-queue directory emits safe bounded diagnostic without leaking path.
        err_buf, out_buf = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err_buf), contextlib.redirect_stdout(out_buf), \
             mock.patch.object(hook_impl, "_is_link_or_reparse", return_value=True):
            self.assertFalse(hook_impl._queue_flush_needed(self.state, now=now))
        self.assertIn("symlink", err_buf.getvalue())
        self.assertNotIn(str(self.state), err_buf.getvalue())
        self.assertEqual(out_buf.getvalue(), "")

        # Unreadable hook-queue directory emits safe diagnostic without leaking path.
        err_buf, out_buf = io.StringIO(), io.StringIO()
        perm_err = PermissionError(errno.EACCES, "Permission denied", str(self.state / "hook-queue"))
        with contextlib.redirect_stderr(err_buf), contextlib.redirect_stdout(out_buf), \
             mock.patch.object(hook_impl.os, "scandir", side_effect=perm_err):
            self.assertFalse(hook_impl._queue_flush_needed(self.state, now=now))
        self.assertIn("PermissionError", err_buf.getvalue())
        self.assertNotIn(str(self.state), err_buf.getvalue())
        self.assertEqual(out_buf.getvalue(), "")

        # Per-entry stat OSError warns at most once and continues scanning valid items.
        reg = _make_stat(stat.S_IFREG | 0o644, now - 1.0)
        bad_entries = [
            _FakeEntry("bad1.json", err=PermissionError(errno.EACCES, "denied")),
            _FakeEntry("bad2.json", err=PermissionError(errno.EACCES, "denied")),
        ]
        good_entries = [_FakeEntry(f"ok-{i}.json", reg) for i in range(3)]
        err_buf, out_buf = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err_buf), contextlib.redirect_stdout(out_buf), \
             mock.patch.object(hook_impl.os, "scandir", return_value=_FakeScandir(bad_entries + good_entries)):
            needed = hook_impl._queue_flush_needed(self.state, max_count=3, max_age=300.0, now=now)
        self.assertTrue(needed)
        self.assertEqual(len(err_buf.getvalue().splitlines()), 1)
        self.assertEqual(out_buf.getvalue(), "")

        # Broken stderr never raises.
        broken_stderr = mock.MagicMock()
        broken_stderr.write.side_effect = BrokenPipeError()
        with mock.patch.object(hook_impl.sys, "stderr", broken_stderr):
            hook_impl._emit_hook_diagnostic("diagnostic\nwith newline")

    def test_worker_spawn_permission_refused_and_other_oserror(self):
        now = 1_700_000_000.0
        for i in range(3):
            self._write_queue_item(f"p-{i}.json", now - 1.0)

        perm_err = PermissionError(errno.EACCES, "Permission denied")
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=True), \
             mock.patch("vesper.fastpath.vault_is_clean", return_value=True), \
             mock.patch.object(hook_impl.subprocess, "Popen", side_effect=perm_err):
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {},
                max_count=3, max_age=300.0, now=now,
            )
        self.assertIsNone(launch.process)
        self.assertEqual(launch.sync_note, hook_impl.WORKER_SPAWN_REFUSED_NOTE)
        self.assertFalse(launch.due)
        self.assertFalse(launch.fast_clean)
        self.assertFalse(launch.queue_flush)

        other_err = OSError(errno.ENOENT, "No such file or directory")
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=True), \
             mock.patch("vesper.fastpath.vault_is_clean", return_value=True), \
             mock.patch.object(hook_impl.subprocess, "Popen", side_effect=other_err):
            with self.assertRaises(OSError):
                hook_impl._select_and_launch_worker(
                    self.vault, self.state, "claude", "UserPromptSubmit", {},
                    max_count=3, max_age=300.0, now=now,
                )

    def test_await_prompt_worker_blocking_vs_nonblocking(self):
        # fast_clean detaches immediately without waiting.
        proc = mock.MagicMock(returncode=None)
        with mock.patch.object(hook_impl, "_detach_child") as detach:
            pending, sync_note = hook_impl._await_prompt_worker(
                proc, fast_clean=True, started=time.monotonic()
            )
        self.assertFalse(pending)
        self.assertIsNone(sync_note)
        proc.wait.assert_not_called()
        detach.assert_called_once_with(proc)

        # Non-fast_clean waits and succeeds cleanly.
        ok_proc = mock.MagicMock(returncode=0)
        with mock.patch.object(hook_impl, "_detach_child") as detach:
            pending, sync_note = hook_impl._await_prompt_worker(
                ok_proc, fast_clean=False, started=time.monotonic()
            )
        self.assertFalse(pending)
        self.assertIsNone(sync_note)
        ok_proc.wait.assert_called_once()
        detach.assert_not_called()

        # Timeout marks pending and detaches.
        slow_proc = mock.MagicMock(returncode=None)
        slow_proc.wait.side_effect = subprocess.TimeoutExpired(cmd="worker", timeout=1.0)
        with mock.patch.object(hook_impl, "_detach_child") as detach:
            pending, sync_note = hook_impl._await_prompt_worker(
                slow_proc, fast_clean=False, started=time.monotonic()
            )
        self.assertTrue(pending)
        self.assertIsNone(sync_note)
        detach.assert_called_once_with(slow_proc)

        # Exit code 77 maps to STATE_WRITE_REFUSED_NOTE.
        refused_proc = mock.MagicMock(returncode=77)
        pending, sync_note = hook_impl._await_prompt_worker(
            refused_proc, fast_clean=False, started=time.monotonic()
        )
        self.assertFalse(pending)
        self.assertEqual(sync_note, hook_impl.STATE_WRITE_REFUSED_NOTE)

        # Other nonzero exit code raises RuntimeError.
        failed_proc = mock.MagicMock(returncode=2)
        with self.assertRaises(RuntimeError):
            hook_impl._await_prompt_worker(
                failed_proc, fast_clean=False, started=time.monotonic()
            )

    def test_metadata_flags_and_acknowledgment_semantics_preserved(self):
        now = time.time()
        keys = []
        for i in range(3):
            payload = {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "sess-meta",
                "prompt": f"turn {i}",
                "no_memory": True,
                "event_id": f"evt-meta-{i}",
            }
            key = hook_impl.enqueue_event(
                self.vault, self.state, payload, "claude",
                at=now, grant_origin={"project": "demo"}, receipt_gate=False,
            )
            keys.append(key)

        fake_proc = mock.MagicMock()
        with self._clean_env(), \
             mock.patch.object(hook_impl, "claim_check", return_value=True), \
             mock.patch("vesper.fastpath.vault_is_clean", return_value=True), \
             mock.patch.object(hook_impl.subprocess, "Popen", return_value=fake_proc) as popen:
            launch = hook_impl._select_and_launch_worker(
                self.vault, self.state, "claude", "UserPromptSubmit", {},
                max_count=3, max_age=300.0, now=now,
            )

        self.assertTrue(launch.queue_flush)
        self.assertIs(launch.process, fake_proc)
        popen.assert_called_once()

        # Queue files and all metadata flags remain intact for the worker to drain and acknowledge.
        for key in keys:
            queued = self.state / "hook-queue" / f"{key}.json"
            self.assertTrue(queued.exists())
            data = json.loads(queued.read_text(encoding="utf-8"))
            self.assertTrue(data.get("no_memory"))
            self.assertTrue(data.get("receipt_gate_off"))
            self.assertTrue(data.get("prompted"))
            self.assertEqual(data.get("project"), "demo")

        # Existing hook-done acknowledgment prevents re-enqueueing acknowledged events.
        acked_key = keys[0]
        (self.state / "hook-queue" / f"{acked_key}.json").unlink()
        (self.state / "hook-done" / f"{acked_key}.json").write_text("{}", encoding="utf-8")
        hook_impl.enqueue_event(
            self.vault, self.state,
            {"hook_event_name": "UserPromptSubmit", "session_id": "sess-meta",
             "prompt": "turn 0", "no_memory": True, "event_id": "evt-meta-0"},
            "claude", at=now, grant_origin={"project": "demo"}, receipt_gate=False,
        )
        self.assertFalse((self.state / "hook-queue" / f"{acked_key}.json").exists())


if __name__ == "__main__":
    unittest.main()
