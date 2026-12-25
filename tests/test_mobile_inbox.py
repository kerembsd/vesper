"""Offline regression tests for the opt-in Vesper Mobile Inbox feature."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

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


def _run_cli(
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
        timeout=60,
    )


def _write_settled_json(path: Path, payload: object, *, age_seconds: float = 10.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    path.write_text(raw, encoding="utf-8")
    ts = time.time() - age_seconds
    os.utime(path, (ts, ts))
    return path


class MobileInboxTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vesper-test-mobile-"))
        self.home = self.tmp / "home"
        (self.home / "tmp").mkdir(parents=True)
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        self.inbox = self.tmp / "icloud-mobile-inbox"
        self.launch_agents = self.tmp / "LaunchAgents"
        self.vault.mkdir()
        self.env = _clean_env(self.home)
        inst = _run_cli(
            [sys.executable, "-B", str(INSTALL), "--vault", str(self.vault), "--state", str(self.state)],
            cwd=REPO_ROOT,
            env=self.env,
        )
        self.assertEqual(inst.returncode, 0, inst.stderr)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _vesper(self, *args: str, tr_locale: bool = False) -> subprocess.CompletedProcess[str]:
        env = _clean_env(self.home, tr_locale=tr_locale) if tr_locale else self.env
        return _run_cli(
            [sys.executable, "-B", str(self.vault / "vesper.py"), *args],
            cwd=self.vault,
            env=env,
        )

    def _enable(self, *, settle_seconds: str = "2.0") -> dict:
        proc = self._vesper(
            "mobile-inbox",
            "enable",
            "--inbox-dir",
            str(self.inbox),
            "--settle-seconds",
            settle_seconds,
            "--launch-agents-dir",
            str(self.launch_agents),
            "--no-launchd",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        return json.loads(proc.stdout)

    def _run_inbox(self, *extra: str) -> dict:
        proc = self._vesper("mobile-inbox", "run", "--json", *extra)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        return json.loads(proc.stdout)

    def test_01_default_off_opt_in_and_no_state_pollution(self) -> None:
        mobile_state = self.state / "mobile_inbox"
        self.assertFalse(mobile_state.exists())

        status_proc = self._vesper("mobile-inbox", "status", "--json")
        self.assertEqual(status_proc.returncode, 0, status_proc.stderr)
        status_data = json.loads(status_proc.stdout)
        self.assertFalse(status_data["enabled"])
        self.assertFalse(mobile_state.exists())

        run_data = self._run_inbox()
        self.assertEqual(run_data["status"], "disabled")
        self.assertFalse(run_data["enabled"])
        self.assertFalse(mobile_state.exists())

    def test_02_accumulated_notes_while_mac_off(self) -> None:
        self._enable()
        notes = [
            {
                "uuid": "11111111-1111-4111-8111-111111111101",
                "captured_at": "2026-12-20T09:15:30+03:00",
                "title": "Sabah yürüyüş fikri",
                "text": "Haftalık planı sadeleştirip önce tek bir küçük ürün çıkaracağım.",
                "input_mode": "dictation",
                "device": "iPhone",
                "tags": ["fikir", "plan"],
                "schema": 1,
            },
            {
                "uuid": "11111111-1111-4111-8111-111111111102",
                "captured_at": "2026-12-21T22:00:00Z",
                "text": "Akşam okuma notu: dağıtık sistemlerde idempotency neden kritik?",
                "input_mode": "text",
                "schema": 1,
            },
        ]
        for idx, item in enumerate(notes):
            _write_settled_json(self.inbox / f"note-{idx}.json", item)

        res = self._run_inbox()
        self.assertEqual(res["status"], "succeeded", res)
        self.assertEqual(res["counts"]["imported"], 2)
        self.assertEqual(res["counts"]["rejected"], 0)
        self.assertEqual(res["counts"]["pending"], 0)

        personal_dir = self.vault / "notes" / "personal"
        md_files = sorted(personal_dir.glob("*.md"))
        self.assertEqual(len(md_files), 2)

        from vesper.frontmatter import parse as fm_parse

        parsed = {}
        for f in md_files:
            meta, body = fm_parse(f.read_text(encoding="utf-8"))
            parsed[meta["mobile_uuid"]] = (meta, body, f)

        m1, b1, _ = parsed["11111111-1111-4111-8111-111111111101"]
        self.assertEqual(m1["captured_at"], "2026-12-20T06:15:30Z")
        self.assertRegex(m1["created_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertRegex(m1["updated_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertNotEqual(m1["created_at"], m1["captured_at"])
        self.assertEqual(m1["visibility"], "internal")
        self.assertIs(m1["remote_allowed"], False)
        self.assertEqual(m1["source_channel"], "mobile-inbox")
        self.assertEqual(m1["input_mode"], "dictation")
        self.assertEqual(b1.strip(), notes[0]["text"])

        m2, b2, _ = parsed["11111111-1111-4111-8111-111111111102"]
        self.assertEqual(m2["captured_at"], "2026-12-21T22:00:00Z")
        self.assertIs(m2["remote_allowed"], False)
        self.assertEqual(b2.strip(), notes[1]["text"])

        # Mobile source files must never be deleted or modified.
        self.assertTrue((self.inbox / "note-0.json").is_file())
        self.assertTrue((self.inbox / "note-1.json").is_file())

    def test_03_missing_and_empty_inbox_then_later_arrival(self) -> None:
        self._enable()
        self.assertFalse(self.inbox.exists())
        res_missing = self._run_inbox()
        self.assertEqual(res_missing["status"], "empty")
        self.assertEqual(res_missing["counts"]["imported"], 0)

        self.inbox.mkdir(parents=True)
        res_empty = self._run_inbox()
        self.assertEqual(res_empty["status"], "empty")

        _write_settled_json(
            self.inbox / "late.json",
            {
                "uuid": "22222222-2222-4222-8222-222222222201",
                "captured_at": "2026-12-22T10:00:00Z",
                "text": "Sonradan senkronize olan not.",
            },
        )
        res_later = self._run_inbox()
        self.assertEqual(res_later["status"], "succeeded")
        self.assertEqual(res_later["counts"]["imported"], 1)

    def test_04_delayed_partial_icloud_sync_and_placeholders(self) -> None:
        self._enable(settle_seconds="5.0")
        self.inbox.mkdir(parents=True)

        # iCloud placeholder should be counted as pending/syncing, not rejected.
        placeholder = self.inbox / ".voice-note.json.icloud"
        placeholder.write_bytes(b"icloud-placeholder")

        # Fresh file younger than settle_seconds should be deferred as pending.
        fresh_path = _write_settled_json(
            self.inbox / "fresh.json",
            {
                "uuid": "33333333-3333-4333-8333-333333333301",
                "captured_at": "2026-12-22T11:00:00Z",
                "text": "Henüz yerleşmemiş dosya.",
            },
            age_seconds=0.0,
        )

        # Truncated JSON simulating partial sync.
        partial_path = _write_settled_json(
            self.inbox / "partial.json",
            '{"uuid": "33333333-3333-4333-8333-333333333302", "captured_at": "2026-12-22T11:05:00Z", "text": "Kısmi',
            age_seconds=10.0,
        )

        res1 = self._run_inbox()
        self.assertEqual(res1["syncing_placeholders"], 1)
        self.assertEqual(res1["counts"]["imported"], 0)
        self.assertEqual(res1["counts"]["pending"], 2)  # 1 syncing placeholder + 1 settling file
        self.assertEqual(res1["counts"]["rejected"], 1)

        # Now settle the fresh file and complete the partial JSON.
        old_ts = time.time() - 20.0
        os.utime(fresh_path, (old_ts, old_ts))
        _write_settled_json(
            partial_path,
            {
                "uuid": "33333333-3333-4333-8333-333333333302",
                "captured_at": "2026-12-22T11:05:00Z",
                "text": "Kısmi dosya artık tamamlandı.",
            },
            age_seconds=15.0,
        )
        placeholder.unlink()

        res2 = self._run_inbox()
        self.assertEqual(res2["status"], "succeeded", res2)
        self.assertEqual(res2["syncing_placeholders"], 0)
        self.assertEqual(res2["counts"]["imported"], 2)
        self.assertEqual(res2["counts"]["pending"], 0)
        self.assertEqual(res2["counts"]["rejected"], 0)

    def test_05_turkish_unicode_verbatim_and_search(self) -> None:
        self._enable()
        verbatim = (
            "---\nBu bir YAML bloğu değil, notun kendi ilk satırı.\n\n"
            "Türkçe karakterler: çğıöşü ÇĞİÖŞÜ âîû.\n"
            "Dikte: Bugün İstanbul toplantısında ödeme altyapısı ve önbellek konusu konuşuldu. 🚀"
        )
        _write_settled_json(
            self.inbox / "tr-note.json",
            {
                "uuid": "44444444-4444-4444-8444-444444444401",
                "captured_at": "2026-12-22T12:00:00Z",
                "title": "İstanbul Toplantısı",
                "text": verbatim,
                "input_mode": "dictation",
            },
        )
        res = self._run_inbox()
        self.assertEqual(res["counts"]["imported"], 1, res)

        md_files = list((self.vault / "notes" / "personal").glob("*.md"))
        self.assertEqual(len(md_files), 1)
        content = md_files[0].read_text(encoding="utf-8")
        self.assertIn(verbatim, content)

        search_proc = self._vesper("search", "--json", "istanbul odeme onbellek")
        self.assertEqual(search_proc.returncode, 0, search_proc.stderr)
        records = json.loads(search_proc.stdout)["records"]
        self.assertTrue(any(r["source"].startswith("notes/personal/") for r in records), records)

        ctx_proc = self._vesper("context", "--harness", "claude", "--no-sync", "İstanbul ödeme")
        self.assertEqual(ctx_proc.returncode, 0, ctx_proc.stderr)
        self.assertIn("notes/personal/", ctx_proc.stdout)

    def test_06_multiple_notes_same_second_and_title(self) -> None:
        self._enable()
        for i in range(5):
            _write_settled_json(
                self.inbox / f"same-{i}.json",
                {
                    "uuid": f"55555555-5555-4555-8555-55555555550{i}",
                    "captured_at": "2026-12-22T13:00:00Z",
                    "title": "Hızlı Not",
                    "text": f"Aynı saniyede alınan not içeriği #{i}.",
                },
            )
        res = self._run_inbox()
        self.assertEqual(res["counts"]["imported"], 5, res)
        md_files = list((self.vault / "notes" / "personal").glob("*.md"))
        self.assertEqual(len(md_files), 5)

        db_path = self.state / "memory.sqlite3"
        with sqlite3.connect(db_path) as db:
            rows = db.execute("SELECT source FROM markdown_sources WHERE source LIKE 'notes/personal/%'").fetchall()
        self.assertEqual(len(rows), 5)

    def test_07_crash_recovery_unverified_uuid(self) -> None:
        self._enable()
        uid = "66666666-6666-4666-8666-666666666601"
        _write_settled_json(
            self.inbox / "crash.json",
            {
                "uuid": uid,
                "captured_at": "2026-12-22T14:00:00Z",
                "title": "Kurtarma Testi",
                "text": "Çökme sonrası çift kayıt olmamalı.",
            },
        )
        res1 = self._run_inbox()
        self.assertEqual(res1["counts"]["imported"], 1)

        # Simulate crash prior to marking verified=1 in ledger.
        ledger = self.state / "mobile_inbox" / "ledger.sqlite3"
        with sqlite3.connect(ledger) as db:
            db.execute("UPDATE imported_uuids SET verified = 0 WHERE uuid = ?", (uid,))
            db.execute("UPDATE inbox_files SET status = 'pending', reason = 'interrupted' WHERE uuid = ?", (uid,))
            db.execute("DELETE FROM meta WHERE key = 'dir_signature'")
            db.commit()

        res2 = self._run_inbox()
        self.assertEqual(res2["counts"]["imported"], 1, res2)
        self.assertEqual(res2["counts"]["rejected"], 0, res2)
        self.assertEqual(len(list((self.vault / "notes" / "personal").glob("*.md"))), 1)

        with sqlite3.connect(ledger) as db:
            verified = db.execute("SELECT verified FROM imported_uuids WHERE uuid = ?", (uid,)).fetchone()[0]
        self.assertEqual(verified, 1)

    def test_08_duplicate_uuid_identical_content(self) -> None:
        self._enable()
        payload = {
            "uuid": "77777777-7777-4777-8777-777777777701",
            "captured_at": "2026-12-22T15:00:00Z",
            "text": "Aynı UUID ile gelen kopya not.",
        }
        _write_settled_json(self.inbox / "orig.json", payload)
        res1 = self._run_inbox()
        self.assertEqual(res1["counts"]["imported"], 1)

        # Re-run unchanged.
        res_unchanged = self._run_inbox()
        self.assertEqual(res_unchanged["status"], "unchanged")

        # Add a second file with identical UUID & payload.
        _write_settled_json(self.inbox / "copy.json", payload)
        res2 = self._run_inbox()
        self.assertEqual(res2["counts"]["duplicate"], 1, res2)
        self.assertEqual(res2["counts"]["rejected"], 0, res2)
        self.assertEqual(len(list((self.vault / "notes" / "personal").glob("*.md"))), 1)

    def test_09_same_uuid_different_content_conflict(self) -> None:
        self._enable()
        uid = "88888888-8888-4888-8888-888888888801"
        _write_settled_json(
            self.inbox / "first.json",
            {"uuid": uid, "captured_at": "2026-12-22T16:00:00Z", "text": "Orijinal metin."},
        )
        res1 = self._run_inbox()
        self.assertEqual(res1["counts"]["imported"], 1)
        note_path = next((self.vault / "notes" / "personal").glob("*.md"))
        original_bytes = note_path.read_bytes()

        _write_settled_json(
            self.inbox / "conflict.json",
            {"uuid": uid, "captured_at": "2026-12-22T16:00:00Z", "text": "Değiştirilmiş metin!"},
        )
        res2 = self._run_inbox()
        self.assertEqual(res2["counts"]["rejected"], 1, res2)
        self.assertEqual(note_path.read_bytes(), original_bytes)

        ledger = self.state / "mobile_inbox" / "ledger.sqlite3"
        with sqlite3.connect(ledger) as db:
            reason = db.execute("SELECT reason FROM inbox_files WHERE filename = 'conflict.json'").fetchone()[0]
        self.assertEqual(reason, "uuid_conflict")

    def test_10_invalid_schemas_unknown_keys_oversized_and_symlink(self) -> None:
        self._enable()
        self.inbox.mkdir(parents=True)

        _write_settled_json(self.inbox / "bad.json", "{not valid json")
        _write_settled_json(self.inbox / "list.json", [1, 2, 3])
        _write_settled_json(
            self.inbox / "bad-uuid.json",
            {"uuid": "not-a-uuid", "captured_at": "2026-12-22T17:00:00Z", "text": "hi"},
        )
        _write_settled_json(
            self.inbox / "naive-ts.json",
            {"uuid": "99999999-9999-4999-8999-999999999901", "captured_at": "2026-12-22T17:00:00", "text": "hi"},
        )
        _write_settled_json(
            self.inbox / "empty.json",
            {"uuid": "99999999-9999-4999-8999-999999999902", "captured_at": "2026-12-22T17:00:00Z", "text": "   \n"},
        )
        _write_settled_json(
            self.inbox / "inject-remote.json",
            {
                "uuid": "99999999-9999-4999-8999-999999999903",
                "captured_at": "2026-12-22T17:00:00Z",
                "text": "Trying to override privacy.",
                "remote_allowed": True,
                "visibility": "public",
                "trust": "trusted",
            },
        )
        _write_settled_json(
            self.inbox / "dup-keys.json",
            '{"uuid": "99999999-9999-4999-8999-999999999904", "uuid": "99999999-9999-4999-8999-999999999905", '
            '"captured_at": "2026-12-22T17:00:00Z", "text": "dup"}',
        )
        big_text = "x" * (520 * 1024)
        _write_settled_json(
            self.inbox / "oversized.json",
            {"uuid": "99999999-9999-4999-8999-999999999906", "captured_at": "2026-12-22T17:00:00Z", "text": big_text},
        )
        outside = self.tmp / "outside.json"
        _write_settled_json(
            outside,
            {"uuid": "99999999-9999-4999-8999-999999999907", "captured_at": "2026-12-22T17:00:00Z", "text": "escape"},
        )
        (self.inbox / "symlink.json").symlink_to(outside)

        res = self._run_inbox()
        self.assertEqual(res["counts"]["imported"], 0, res)
        self.assertEqual(res["counts"]["rejected"], 9, res)
        self.assertFalse((self.vault / "notes" / "personal").exists())

    def test_11_parallel_execution_busy_lock(self) -> None:
        self._enable()
        import fcntl

        lock_path = self.state / "mobile_inbox" / "run.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            res = self._run_inbox()
            self.assertEqual(res["status"], "busy", res)
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def test_12_failed_write_stays_pending_and_retries(self) -> None:
        from vesper import mobile_inbox
        from vesper.core import MemoryStore
        from vesper.sync import SyncEngine

        self._enable()
        _write_settled_json(
            self.inbox / "retry-me.json",
            {
                "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "captured_at": "2026-12-22T18:00:00Z",
                "text": "Geçici hata sonrası yeniden denenecek not.",
            },
        )

        def make_sync():
            return SyncEngine(self.vault, self.state)

        with mock.patch.object(SyncEngine, "verify_indexed_notes", side_effect=RuntimeError("simulated index error")):
            res_fail = mobile_inbox.run_inbox(self.vault, self.state, make_sync=make_sync)

        self.assertEqual(res_fail["counts"]["pending"], 1, res_fail)
        self.assertEqual(res_fail["counts"]["imported"], 0, res_fail)

        res_retry = mobile_inbox.retry_inbox(self.vault, self.state, make_sync=make_sync)
        self.assertEqual(res_retry["counts"]["imported"], 1, res_retry)
        self.assertEqual(res_retry["counts"]["pending"], 0, res_retry)

    def test_13_secret_filtering_mask_and_refuse(self) -> None:
        fake_secret = "sk-" + "a1b2c3d4e5f6" * 4
        self._enable()
        _write_settled_json(
            self.inbox / "secret.json",
            {
                "uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                "captured_at": "2026-12-22T19:00:00Z",
                "text": f"API anahtarı denemesi: {fake_secret}",
            },
        )

        # Default preferences have secret_filter off -> refuse raw secret.
        res_off = self._run_inbox()
        self.assertEqual(res_off["counts"]["imported"], 0, res_off)
        self.assertEqual(res_off["counts"]["rejected"], 1, res_off)
        if (self.vault / "notes" / "personal").exists():
            for f in (self.vault / "notes" / "personal").glob("*.md"):
                self.assertNotIn(fake_secret, f.read_text(encoding="utf-8"))

        # Enable secret_filter and retry -> secret must be masked, never stored raw.
        pref = self._vesper("preferences", "--secret-filter", "on", "--json")
        self.assertEqual(pref.returncode, 0, pref.stderr)

        res_retry = self._vesper("mobile-inbox", "retry", "--json")
        self.assertEqual(res_retry.returncode, 0, res_retry.stderr)
        data = json.loads(res_retry.stdout)
        self.assertEqual(data["counts"]["imported"], 1, data)
        md_file = next((self.vault / "notes" / "personal").glob("*.md"))
        text = md_file.read_text(encoding="utf-8")
        self.assertNotIn(fake_secret, text)

    def test_14_privacy_and_remote_advisor_block(self) -> None:
        from vesper.core import MemoryStore
        from vesper.frontmatter import parse as fm_parse, remote_allowed
        from vesper.jev import advisor_gate

        self._enable()
        _write_settled_json(
            self.inbox / "private-check.json",
            {
                "uuid": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                "captured_at": "2026-12-22T20:00:00Z",
                "text": "Kişisel not dış danışmana gitmemeli.",
            },
        )
        res = self._run_inbox()
        self.assertEqual(res["counts"]["imported"], 1, res)

        md_file = next((self.vault / "notes" / "personal").glob("*.md"))
        meta, _ = fm_parse(md_file.read_text(encoding="utf-8"))
        self.assertIs(meta.get("remote_allowed"), False)
        self.assertFalse(remote_allowed(meta))
        store = MemoryStore(self.state, self.vault, read_only=True)
        record_with_source = dict(meta, source=md_file.relative_to(self.vault).as_posix())
        self.assertFalse(advisor_gate(store)(record_with_source))

        # Local context still retrieves the personal note.
        ctx = self._vesper("context", "--harness", "claude", "--no-sync", "dış danışmana")
        self.assertEqual(ctx.returncode, 0, ctx.stderr)
        self.assertIn("notes/personal/", ctx.stdout)

    def test_15_launchd_plist_disable_and_english_cli(self) -> None:
        enabled = self._enable(settle_seconds="3.0")
        self.assertTrue(enabled["enabled"])
        plist_path = Path(enabled["launchd"]["plist_path"])
        self.assertTrue(plist_path.is_file())
        plist = plistlib.loads(plist_path.read_bytes())
        self.assertIs(plist["RunAtLoad"], True)
        self.assertEqual(plist["StartInterval"], 120)
        self.assertEqual(plist["WorkingDirectory"], str(self.vault.resolve()))
        self.assertIn("mobile-inbox", plist["ProgramArguments"])
        self.assertIn("run", plist["ProgramArguments"])

        # Human CLI output stays English under Turkish locale.
        human_status = self._vesper("mobile-inbox", "status", "--human", tr_locale=True)
        self.assertEqual(human_status.returncode, 0, human_status.stderr)
        self.assertIn("Mobile Inbox:", human_status.stdout)
        self.assertNotIn("Gelen Kutusu", human_status.stdout)

        # Disable removes plist and preserves vault notes.
        dis = self._vesper(
            "mobile-inbox",
            "disable",
            "--launch-agents-dir",
            str(self.launch_agents),
            "--no-launchd",
            "--json",
        )
        self.assertEqual(dis.returncode, 0, dis.stderr)
        self.assertFalse(json.loads(dis.stdout)["enabled"])
        self.assertFalse(plist_path.exists())

    def test_16_same_batch_uuid_conflict_preserves_rejected_and_retries(self) -> None:
        from vesper import mobile_inbox
        from vesper.sync import SyncEngine

        self._enable()
        uid = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
        _write_settled_json(
            self.inbox / "01-first.json",
            {"uuid": uid, "captured_at": "2026-12-23T10:00:00Z", "text": "Birinci payload."},
        )
        _write_settled_json(
            self.inbox / "02-conflict.json",
            {"uuid": uid, "captured_at": "2026-12-23T10:00:00Z", "text": "Farklı çakışan payload."},
        )

        res1 = self._run_inbox()
        self.assertEqual(res1["status"], "partial", res1)
        self.assertEqual(res1["counts"]["imported"], 1, res1)
        self.assertEqual(res1["counts"]["rejected"], 1, res1)
        self.assertEqual(res1["counts"]["pending"], 0, res1)
        self.assertEqual(res1["counts"]["duplicate"], 0, res1)

        md_files = list((self.vault / "notes" / "personal").glob("*.md"))
        self.assertEqual(len(md_files), 1)
        self.assertIn("Birinci payload.", md_files[0].read_text(encoding="utf-8"))
        self.assertNotIn("Farklı çakışan payload.", md_files[0].read_text(encoding="utf-8"))

        ledger = self.state / "mobile_inbox" / "ledger.sqlite3"
        with sqlite3.connect(ledger) as db:
            rows = {
                name: (status, reason)
                for name, status, reason in db.execute(
                    "SELECT filename, status, reason FROM inbox_files ORDER BY filename"
                ).fetchall()
            }
        self.assertEqual(rows["01-first.json"], ("imported", None))
        self.assertEqual(rows["02-conflict.json"], ("rejected", "uuid_conflict"))

        res_retry = self._vesper("mobile-inbox", "retry", "--json")
        self.assertEqual(res_retry.returncode, 0, res_retry.stderr)
        retry_data = json.loads(res_retry.stdout)
        self.assertEqual(retry_data["counts"]["imported"], 1, retry_data)
        self.assertEqual(retry_data["counts"]["rejected"], 1, retry_data)
        self.assertEqual(retry_data["counts"]["duplicate"], 0, retry_data)
        with sqlite3.connect(ledger) as db:
            rows_after = {
                name: (status, reason)
                for name, status, reason in db.execute(
                    "SELECT filename, status, reason FROM inbox_files ORDER BY filename"
                ).fetchall()
            }
        self.assertEqual(rows_after["01-first.json"], ("imported", None))
        self.assertEqual(rows_after["02-conflict.json"], ("rejected", "uuid_conflict"))

        # Second scenario: conflict in same batch while verify_indexed_notes fails, then retry.
        uid2 = "dddddddd-dddd-4ddd-8ddd-dddddddddd02"
        _write_settled_json(
            self.inbox / "11-first.json",
            {"uuid": uid2, "captured_at": "2026-12-23T10:05:00Z", "text": "İkinci orijinal."},
        )
        _write_settled_json(
            self.inbox / "12-conflict.json",
            {"uuid": uid2, "captured_at": "2026-12-23T10:05:00Z", "text": "İkinci çakışma."},
        )

        def make_sync():
            return SyncEngine(self.vault, self.state)

        with mock.patch.object(SyncEngine, "verify_indexed_notes", side_effect=RuntimeError("boom")):
            fail_res = mobile_inbox.run_inbox(self.vault, self.state, make_sync=make_sync)
        self.assertEqual(fail_res["counts"]["pending"], 1, fail_res)
        self.assertEqual(fail_res["counts"]["rejected"], 2, fail_res)
        with sqlite3.connect(ledger) as db:
            row12 = db.execute(
                "SELECT status, reason FROM inbox_files WHERE filename = '12-conflict.json'"
            ).fetchone()
        self.assertEqual(row12, ("rejected", "uuid_conflict"))

        retry2 = mobile_inbox.retry_inbox(self.vault, self.state, make_sync=make_sync)
        self.assertEqual(retry2["counts"]["imported"], 2, retry2)
        self.assertEqual(retry2["counts"]["rejected"], 2, retry2)
        self.assertEqual(retry2["counts"]["pending"], 0, retry2)
        with sqlite3.connect(ledger) as db:
            rows2 = {
                name: (status, reason)
                for name, status, reason in db.execute(
                    "SELECT filename, status, reason FROM inbox_files WHERE filename IN ('11-first.json', '12-conflict.json')"
                ).fetchall()
            }
        self.assertEqual(rows2["11-first.json"], ("imported", None))
        self.assertEqual(rows2["12-conflict.json"], ("rejected", "uuid_conflict"))

    def test_17_same_batch_identical_duplicate_recorded_on_first_run_and_retry(self) -> None:
        from vesper import mobile_inbox
        from vesper.sync import SyncEngine

        self._enable()
        payload = {
            "uuid": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
            "captured_at": "2026-12-23T11:00:00Z",
            "text": "Aynı batch içinde özdeş kopya not.",
        }
        _write_settled_json(self.inbox / "01-orig.json", payload)
        _write_settled_json(self.inbox / "02-copy.json", payload)

        res1 = self._run_inbox()
        self.assertEqual(res1["status"], "succeeded", res1)
        self.assertEqual(res1["counts"]["submitted"], 2, res1)
        self.assertEqual(res1["counts"]["imported"], 1, res1)
        self.assertEqual(res1["counts"]["duplicate"], 1, res1)
        self.assertEqual(res1["counts"]["rejected"], 0, res1)
        self.assertEqual(res1["counts"]["pending"], 0, res1)
        self.assertEqual(len(list((self.vault / "notes" / "personal").glob("*.md"))), 1)

        ledger = self.state / "mobile_inbox" / "ledger.sqlite3"
        with sqlite3.connect(ledger) as db:
            rows = {
                name: (status, reason)
                for name, status, reason in db.execute(
                    "SELECT filename, status, reason FROM inbox_files ORDER BY filename"
                ).fetchall()
            }
        self.assertEqual(rows["01-orig.json"], ("imported", None))
        self.assertEqual(rows["02-copy.json"], ("duplicate", "duplicate_uuid"))

        res_unchanged = self._run_inbox()
        self.assertEqual(res_unchanged["status"], "unchanged", res_unchanged)

        res_retry = self._vesper("mobile-inbox", "retry", "--json")
        self.assertEqual(res_retry.returncode, 0, res_retry.stderr)
        retry_data = json.loads(res_retry.stdout)
        self.assertEqual(retry_data["counts"]["imported"], 1, retry_data)
        self.assertEqual(retry_data["counts"]["duplicate"], 1, retry_data)
        with sqlite3.connect(ledger) as db:
            rows_after = {
                name: (status, reason)
                for name, status, reason in db.execute(
                    "SELECT filename, status, reason FROM inbox_files ORDER BY filename"
                ).fetchall()
            }
        self.assertEqual(rows_after["01-orig.json"], ("imported", None))
        self.assertEqual(rows_after["02-copy.json"], ("duplicate", "duplicate_uuid"))

        # Second scenario: identical copy in same batch when verify_indexed_notes fails, then retry.
        payload2 = {
            "uuid": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeee02",
            "captured_at": "2026-12-23T11:05:00Z",
            "text": "Hata sonrası özdeş kopya.",
        }
        _write_settled_json(self.inbox / "11-orig.json", payload2)
        _write_settled_json(self.inbox / "12-copy.json", payload2)

        def make_sync():
            return SyncEngine(self.vault, self.state)

        with mock.patch.object(SyncEngine, "verify_indexed_notes", side_effect=RuntimeError("boom")):
            fail_res = mobile_inbox.run_inbox(self.vault, self.state, make_sync=make_sync)
        self.assertEqual(fail_res["counts"]["pending"], 2, fail_res)
        with sqlite3.connect(ledger) as db:
            fail_rows = {
                name: status
                for name, status in db.execute(
                    "SELECT filename, status FROM inbox_files WHERE filename IN ('11-orig.json', '12-copy.json')"
                ).fetchall()
            }
        self.assertEqual(fail_rows, {"11-orig.json": "pending", "12-copy.json": "pending"})

        retry2 = mobile_inbox.retry_inbox(self.vault, self.state, make_sync=make_sync)
        self.assertEqual(retry2["counts"]["imported"], 2, retry2)
        self.assertEqual(retry2["counts"]["duplicate"], 2, retry2)
        self.assertEqual(retry2["counts"]["pending"], 0, retry2)
        with sqlite3.connect(ledger) as db:
            ok_rows = {
                name: (status, reason)
                for name, status, reason in db.execute(
                    "SELECT filename, status, reason FROM inbox_files WHERE filename IN ('11-orig.json', '12-copy.json')"
                ).fetchall()
            }
        self.assertEqual(ok_rows["11-orig.json"], ("imported", None))
        self.assertEqual(ok_rows["12-copy.json"], ("duplicate", "duplicate_uuid"))

    def test_18_secret_in_title_and_body_never_leaks_into_filename(self) -> None:
        fake_title_secret = "sk-" + "f0e1d2c3b4a5" * 4
        fake_body_secret = "sk-" + "9a8b7c6d5e4f" * 4
        self._enable()
        _write_settled_json(
            self.inbox / "title-secret.json",
            {
                "uuid": "f1f1f1f1-f1f1-41f1-81f1-f1f1f1f1f101",
                "captured_at": "2026-12-23T12:00:00Z",
                "title": f"Token {fake_title_secret}",
                "text": "Başlıktaki sahte anahtar dosya adına sızmamalı.",
            },
        )

        # With secret_filter off -> refused, nothing written.
        res_off = self._run_inbox()
        self.assertEqual(res_off["counts"]["imported"], 0, res_off)
        self.assertEqual(res_off["counts"]["rejected"], 1, res_off)
        self.assertFalse((self.vault / "notes" / "personal").exists())

        # Enable secret_filter, retry, and add another note with secret on first body line (no title).
        pref = self._vesper("preferences", "--secret-filter", "on", "--json")
        self.assertEqual(pref.returncode, 0, pref.stderr)
        res_retry = self._vesper("mobile-inbox", "retry", "--json")
        self.assertEqual(res_retry.returncode, 0, res_retry.stderr)
        self.assertEqual(json.loads(res_retry.stdout)["counts"]["imported"], 1)

        _write_settled_json(
            self.inbox / "body-secret.json",
            {
                "uuid": "f1f1f1f1-f1f1-41f1-81f1-f1f1f1f1f102",
                "captured_at": "2026-12-23T12:01:00Z",
                "text": f"İlk satır anahtar {fake_body_secret}\nİkinci satır normal.",
            },
        )
        res_body = self._run_inbox()
        self.assertEqual(res_body["counts"]["imported"], 2, res_body)

        name_re = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.md$")
        md_files = sorted((self.vault / "notes" / "personal").glob("*.md"))
        self.assertEqual(len(md_files), 2)
        for f in md_files:
            self.assertRegex(f.name, name_re)
            lower_name = f.name.lower()
            lower_body = f.read_text(encoding="utf-8").lower()
            self.assertNotIn(fake_title_secret.lower(), lower_name)
            self.assertNotIn(fake_body_secret.lower(), lower_name)
            self.assertNotIn(fake_title_secret.lower(), lower_body)
            self.assertNotIn(fake_body_secret.lower(), lower_body)

        ledger = self.state / "mobile_inbox" / "ledger.sqlite3"
        with sqlite3.connect(ledger) as db:
            sources = [r[0] for r in db.execute("SELECT target_source FROM inbox_files WHERE target_source IS NOT NULL").fetchall()]
        self.assertEqual(len(sources), 2)
        for src in sources:
            self.assertNotIn(fake_title_secret.lower(), src.lower())
            self.assertNotIn(fake_body_secret.lower(), src.lower())

        with sqlite3.connect(self.state / "memory.sqlite3") as db:
            idx_sources = [r[0] for r in db.execute("SELECT source FROM markdown_sources WHERE source LIKE 'notes/personal/%'").fetchall()]
        self.assertEqual(len(idx_sources), 2)
        for src in idx_sources:
            self.assertNotIn(fake_title_secret.lower(), src.lower())
            self.assertNotIn(fake_body_secret.lower(), src.lower())

    def test_19_escaped_lone_surrogates_rejected_per_file_without_blocking_batch(self) -> None:
        self._enable()
        _write_settled_json(
            self.inbox / "01-bad-title.json",
            '{"uuid":"f2f2f2f2-f2f2-42f2-82f2-f2f2f2f2f201","captured_at":"2026-12-23T13:00:00Z","title":"bad\\ud800title","text":"ok"}',
        )
        _write_settled_json(
            self.inbox / "02-bad-device.json",
            '{"uuid":"f2f2f2f2-f2f2-42f2-82f2-f2f2f2f2f202","captured_at":"2026-12-23T13:00:00Z","device":"iPhone\\udc00","text":"ok"}',
        )
        _write_settled_json(
            self.inbox / "03-bad-tags.json",
            '{"uuid":"f2f2f2f2-f2f2-42f2-82f2-f2f2f2f2f203","captured_at":"2026-12-23T13:00:00Z","tags":["ok\\ud83d"],"text":"ok"}',
        )
        _write_settled_json(
            self.inbox / "04-bad-text.json",
            '{"uuid":"f2f2f2f2-f2f2-42f2-82f2-f2f2f2f2f204","captured_at":"2026-12-23T13:00:00Z","text":"bad\\ud800text"}',
        )
        _write_settled_json(
            self.inbox / "05-valid.json",
            {
                "uuid": "f2f2f2f2-f2f2-42f2-82f2-f2f2f2f2f205",
                "captured_at": "2026-12-23T13:00:00Z",
                "title": "Geçerli Not",
                "text": "Bozuk surrogate kayıtlar bunu engellememeli.",
                "tags": ["gecerli"],
                "device": "iPhone",
            },
        )

        res = self._run_inbox()
        self.assertEqual(res["status"], "partial", res)
        self.assertEqual(res["counts"]["imported"], 1, res)
        self.assertEqual(res["counts"]["rejected"], 4, res)
        self.assertEqual(res["counts"]["pending"], 0, res)

        md_files = list((self.vault / "notes" / "personal").glob("*.md"))
        self.assertEqual(len(md_files), 1)
        self.assertIn("Bozuk surrogate kayıtlar bunu engellememeli.", md_files[0].read_text(encoding="utf-8"))

        ledger = self.state / "mobile_inbox" / "ledger.sqlite3"
        with sqlite3.connect(ledger) as db:
            rows = {
                name: (status, reason)
                for name, status, reason in db.execute(
                    "SELECT filename, status, reason FROM inbox_files ORDER BY filename"
                ).fetchall()
            }
        self.assertEqual(rows["01-bad-title.json"], ("rejected", "invalid_title"))
        self.assertEqual(rows["02-bad-device.json"], ("rejected", "invalid_device"))
        self.assertEqual(rows["03-bad-tags.json"], ("rejected", "invalid_tags"))
        self.assertEqual(rows["04-bad-text.json"], ("rejected", "invalid_text"))
        self.assertEqual(rows["05-valid.json"], ("imported", None))

        retry_proc = self._vesper("mobile-inbox", "retry", "--json")
        self.assertEqual(retry_proc.returncode, 0, retry_proc.stderr)
        retry_data = json.loads(retry_proc.stdout)
        self.assertEqual(retry_data["counts"]["imported"], 1, retry_data)
        self.assertEqual(retry_data["counts"]["rejected"], 4, retry_data)

    def test_20_uninstall_disables_mobile_inbox_and_preserves_notes_and_ledger(self) -> None:
        from vesper import mobile_inbox

        # Enable with plist placed inside isolated LaunchAgents dir for cross-platform CI parity.
        en_proc = self._vesper(
            "mobile-inbox",
            "enable",
            "--inbox-dir",
            str(self.inbox),
            "--settle-seconds",
            "2.0",
            "--launch-agents-dir",
            str(self.launch_agents),
            "--no-launchd",
            "--json",
        )
        self.assertEqual(en_proc.returncode, 0, en_proc.stderr + en_proc.stdout)
        enabled = json.loads(en_proc.stdout)
        plist_path = Path(enabled["launchd"]["plist_path"])
        config_path = self.state / "mobile_inbox" / "config.json"
        ledger_path = self.state / "mobile_inbox" / "ledger.sqlite3"
        self.assertTrue(plist_path.is_file())
        self.assertTrue(json.loads(config_path.read_text(encoding="utf-8"))["enabled"])

        _write_settled_json(
            self.inbox / "keep-me.json",
            {
                "uuid": "f3f3f3f3-f3f3-43f3-83f3-f3f3f3f3f301",
                "captured_at": "2026-12-23T14:00:00Z",
                "title": "Silinmeyecek Not",
                "text": "Uninstall sonrası not ve ledger korunmalı.",
            },
        )
        res = self._run_inbox()
        self.assertEqual(res["counts"]["imported"], 1, res)
        md_file = next((self.vault / "notes" / "personal").glob("*.md"))
        original_note_bytes = md_file.read_bytes()
        with sqlite3.connect(ledger_path) as db:
            before_files = db.execute("SELECT filename, uuid, status FROM inbox_files").fetchall()
            before_uuids = db.execute("SELECT uuid, verified FROM imported_uuids").fetchall()

        # Conflict during uninstall must NOT disable Mobile Inbox or remove plist.
        managed_file = self.vault / "vesper.py"
        original_managed_bytes = managed_file.read_bytes()
        managed_file.write_bytes(original_managed_bytes + b"\n# local conflict\n")
        un_conflict = _run_cli(
            [sys.executable, "-B", str(INSTALL), "--uninstall", "--vault", str(self.vault), "--state", str(self.state)],
            cwd=REPO_ROOT,
            env=self.env,
        )
        self.assertNotEqual(un_conflict.returncode, 0)
        self.assertTrue(plist_path.is_file())
        self.assertTrue(json.loads(config_path.read_text(encoding="utf-8"))["enabled"])

        # Restore managed file and run uninstall -> disables Mobile Inbox, removes plist, preserves notes/ledger.
        managed_file.write_bytes(original_managed_bytes)
        un_ok = _run_cli(
            [sys.executable, "-B", str(INSTALL), "--uninstall", "--vault", str(self.vault), "--state", str(self.state)],
            cwd=REPO_ROOT,
            env=self.env,
        )
        self.assertEqual(un_ok.returncode, 0, un_ok.stderr + un_ok.stdout)
        self.assertFalse(plist_path.exists())
        self.assertFalse(json.loads(config_path.read_text(encoding="utf-8"))["enabled"])
        self.assertTrue(md_file.is_file())
        self.assertEqual(md_file.read_bytes(), original_note_bytes)
        self.assertTrue(ledger_path.is_file())
        with sqlite3.connect(ledger_path) as db:
            after_files = db.execute("SELECT filename, uuid, status FROM inbox_files").fetchall()
            after_uuids = db.execute("SELECT uuid, verified FROM imported_uuids").fetchall()
        self.assertEqual(after_files, before_files)
        self.assertEqual(after_uuids, before_uuids)

        # Second uninstall is idempotent and still preserves notes/ledger.
        un_again = _run_cli(
            [sys.executable, "-B", str(INSTALL), "--uninstall", "--vault", str(self.vault), "--state", str(self.state)],
            cwd=REPO_ROOT,
            env=self.env,
        )
        self.assertEqual(un_again.returncode, 0, un_again.stderr + un_again.stdout)
        self.assertEqual(md_file.read_bytes(), original_note_bytes)
        self.assertTrue(ledger_path.is_file())
        self.assertFalse(json.loads(config_path.read_text(encoding="utf-8"))["enabled"])
        self.assertEqual(mobile_inbox.read_config(self.state)[0]["enabled"], False)


if __name__ == "__main__":
    unittest.main()
