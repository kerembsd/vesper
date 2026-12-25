"""Lifecycle, hooks, bridge/gate, and reconcile tests for Vesper."""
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


def _has_emoji(text: str) -> bool:
    for ch in text:
        cp = ord(ch)
        if (
            0x1F300 <= cp <= 0x1FAFF
            or 0x2600 <= cp <= 0x27BF
            or 0xFE00 <= cp <= 0xFE0F
            or cp == 0x200D
        ):
            return True
    return False


def _clean_env(home: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CLAUDE_", "CODEX_", "ANTIGRAVITY_", "GEMINI_", "BEYIN_", "VESPER_"))
    }
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    if home.drive:
        env["HOMEDRIVE"] = home.drive
        env["HOMEPATH"] = str(home)[len(home.drive):]
    env["XDG_STATE_HOME"] = str(home / ".local" / "state")
    env["TMPDIR"] = str(home / "tmp")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_COLOR"] = "1"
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


class LifecycleHooksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vesper-test-lifecycle-"))
        self.home = self.tmp / "home"
        (self.home / "tmp").mkdir(parents=True)
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".codex").mkdir(parents=True)
        (self.home / ".gemini" / "antigravity").mkdir(parents=True)
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        self.vault.mkdir()
        self.env = _clean_env(self.home)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _install(self, vault: Path | None = None, state: Path | None = None, *extra: str) -> subprocess.CompletedProcess[str]:
        v = vault or self.vault
        s = state or self.state
        return _run([sys.executable, "-B", str(INSTALL), "--vault", str(v), "--state", str(s), *extra], cwd=REPO_ROOT, env=self.env)

    def _vault_pyc_files(self, vault: Path) -> list[Path]:
        return [p for p in vault.rglob("*") if p.name == "__pycache__" or p.suffix == ".pyc"]

    def test_minimal_fresh_vault_layout(self) -> None:
        inst = self._install()
        self.assertEqual(inst.returncode, 0, inst.stderr)
        self.assertEqual(json.loads(inst.stdout)["status"], "installed")

        visible_root = {p.name for p in self.vault.iterdir() if not p.name.startswith(".")}
        self.assertEqual(visible_root, {"AGENTS.md", "CLAUDE.md", "vesper.py", "memory"})

        memory_dir = self.vault / "memory"
        self.assertTrue(memory_dir.is_dir())
        memory_entries = {p.name for p in memory_dir.iterdir()}
        self.assertEqual(memory_entries, {"Core.md", "Journal.md", "Rules.md", "Session.md", "Threads.md"})

        # No Templates, Kisi.md, or Kurallar-Detay.md by default
        all_paths = list(self.vault.rglob("*"))
        names = {p.name for p in all_paths}
        self.assertNotIn("Templates", names)
        self.assertNotIn("templates", names)
        self.assertNotIn("Kisi.md", names)
        self.assertNotIn("Kurallar-Detay.md", names)
        self.assertNotIn("Rules-Detail.md", names)

        # Zero emojis in any installed vault filename
        emoji_paths = [str(p.relative_to(self.vault)) for p in all_paths if _has_emoji(p.name)]
        self.assertEqual(emoji_paths, [], f"emoji filenames found: {emoji_paths}")

        # Zero .pyc / __pycache__ inside the vault
        self.assertEqual(self._vault_pyc_files(self.vault), [])

    def test_install_plan_reinstall_uninstall_and_zero_pyc(self) -> None:
        # --plan writes nothing
        plan = self._install(self.vault, self.state, "--plan")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        data = json.loads(plan.stdout)
        self.assertEqual(data["status"], "plan")
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertFalse(self.state.exists())

        # --plan + --uninstall must be mutually exclusive
        conflict = self._install(self.vault, self.state, "--plan", "--uninstall")
        self.assertEqual(conflict.returncode, 2)

        # state inside vault returns clean JSON error (no traceback)
        bad = self._install(self.vault, self.vault / "inside-state")
        self.assertEqual(bad.returncode, 1)
        self.assertNotIn("Traceback", bad.stderr)
        err = json.loads(bad.stderr)
        self.assertEqual(err["error"], "ValueError")

        # preserve user files & custom hooks
        (self.vault / "Personal.md").write_text("# Personal\n\nKeep me.\n", encoding="utf-8")
        (self.vault / "AGENTS.md").write_text("# Custom AGENTS\n\nUser note.\n", encoding="utf-8")
        (self.vault / ".claude").mkdir(parents=True)
        user_settings = {
            "permissions": {"allow": ["Read"]},
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo user-stop"}]}]},
        }
        (self.vault / ".claude" / "settings.local.json").write_text(json.dumps(user_settings), encoding="utf-8")

        inst = self._install()
        self.assertEqual(inst.returncode, 0, inst.stderr)
        self.assertEqual(json.loads(inst.stdout)["status"], "installed")

        # idempotent reinstall
        reinst = self._install()
        self.assertEqual(reinst.returncode, 0, reinst.stderr)
        self.assertEqual(json.loads(reinst.stdout)["status"], "installed")

        # sync populates <state>/pycache, never vault
        sync = _run([sys.executable, "-B", str(self.vault / "vesper.py"), "sync"], cwd=self.vault, env=self.env)
        self.assertEqual(sync.returncode, 0, sync.stderr)
        self.assertEqual(self._vault_pyc_files(self.vault), [])
        self.assertTrue((self.state / "pycache").is_dir())
        self.assertGreater(len(list((self.state / "pycache").rglob("*.pyc"))), 0)

        # uninstall preserves user content and custom hooks
        uninst = self._install(self.vault, self.state, "--uninstall")
        self.assertEqual(uninst.returncode, 0, uninst.stderr)
        self.assertEqual(json.loads(uninst.stdout)["status"], "uninstalled")
        self.assertEqual((self.vault / "Personal.md").read_text(encoding="utf-8"), "# Personal\n\nKeep me.\n")
        self.assertIn("User note.", (self.vault / "AGENTS.md").read_text(encoding="utf-8"))
        restored_settings = json.loads((self.vault / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
        self.assertEqual(restored_settings, user_settings)

    def test_hooks_all_three_clients_and_malformed_json(self) -> None:
        self.assertEqual(self._install().returncode, 0)
        (self.vault / "knowledge").mkdir(parents=True, exist_ok=True)
        (self.vault / "knowledge" / "atlas.md").write_text(
            "---\ntitle: Atlas Architecture\nvisibility: internal\n---\n# Atlas\n\nAtlas cache uses sqlite.\n",
            encoding="utf-8",
        )
        sync = _run([sys.executable, "-B", str(self.vault / "vesper.py"), "sync"], cwd=self.vault, env=self.env)
        self.assertEqual(sync.returncode, 0, sync.stderr)

        hook = self.vault / ".claude" / "scripts" / "vesper_hook.py"
        cases = [
            ("claude", None, {"hook_event_name": "SessionStart", "session_id": "c1", "source": "startup"}),
            ("claude", None, {"hook_event_name": "UserPromptSubmit", "session_id": "c1", "prompt": "atlas cache"}),
            ("claude", None, {"hook_event_name": "Stop", "session_id": "c1"}),
            ("codex", None, {"hook_event_name": "SessionStart", "session_id": "x1", "source": "startup"}),
            ("codex", None, {"hook_event_name": "UserPromptSubmit", "session_id": "x1", "prompt": "atlas cache"}),
            ("codex", None, {"hook_event_name": "Stop", "session_id": "x1"}),
            ("antigravity", "SessionStart", {"conversationId": "a1"}),
            ("antigravity", "PreInvocation", {"conversationId": "a1", "invocationNum": 0, "lastUserInput": "atlas cache"}),
            ("antigravity", "Stop", {"conversationId": "a1", "fullyIdle": True, "terminationReason": "end_turn"}),
        ]
        for harness, event, payload in cases:
            cmd = [sys.executable, "-B", str(hook), "--vault", str(self.vault), "--state", str(self.state), "--harness", harness]
            if event:
                cmd.extend(["--event", event])
            res = _run(cmd, cwd=self.vault, env=self.env, stdin=json.dumps(payload))
            self.assertEqual(res.returncode, 0, f"{harness}/{event}: {res.stderr}")
            json.loads(res.stdout)

        # Non-dict JSON payloads must not record AttributeError in hook-error.json
        for bad_json in ("[1, 2, 3]", "null", "42", '"hello"'):
            res = _run(
                [sys.executable, "-B", str(hook), "--vault", str(self.vault), "--state", str(self.state), "--harness", "claude"],
                cwd=self.vault,
                env=self.env,
                stdin=bad_json,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "{}")
        self.assertFalse((self.state / "hook-error.json").exists())
        self.assertEqual(self._vault_pyc_files(self.vault), [])

    def test_gate_bridge_lifecycle(self) -> None:
        self.assertEqual(self._install().returncode, 0)
        ext_repo = self.tmp / "ext-repo"
        ext_repo.mkdir()
        _run(["git", "init", "-q"], cwd=ext_repo, env=self.env)

        # English `gate setup` writes vesper_bridge.py (never beyin/bridge.py or vesper/bridge.py)
        setup = _run([sys.executable, "-B", str(self.vault / "vesper.py"), "gate", "setup", "--json"], cwd=self.vault, env=self.env)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        import base64
        import re

        def _expand_encoded_commands(raw_text: str) -> str:
            parts = [raw_text]
            for encoded in re.findall(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", raw_text):
                parts.append(base64.b64decode(encoded).decode("utf-16-le"))
            return "\n".join(parts)

        for cfg_path in (
            self.home / ".claude" / "settings.json",
            self.home / ".codex" / "hooks.json",
            self.home / ".gemini" / "config" / "hooks.json",
        ):
            self.assertTrue(cfg_path.is_file(), f"missing {cfg_path}")
            text = _expand_encoded_commands(cfg_path.read_text(encoding="utf-8"))
            self.assertIn("vesper_bridge.py", text)
            self.assertNotIn("beyin/bridge.py", text)
            self.assertNotIn("vesper/bridge.py", text)

        # English `status` recognizes all 3 installed clients
        st = _run([sys.executable, "-B", str(self.vault / "vesper.py"), "status", "--json"], cwd=self.vault, env=self.env)
        self.assertEqual(st.returncode, 0, st.stderr)
        mine = sorted(name for name, state in json.loads(st.stdout).get("clients", {}).items() if state == "mine")
        self.assertEqual(mine, ["antigravity", "claude", "codex"])

        # Invoke installed Claude global hook command from inside ext_repo
        settings = json.loads((self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        cmd_str = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        hook_res = subprocess.run(
            cmd_str,
            shell=True,
            cwd=str(ext_repo),
            env=self.env,
            input=json.dumps({"hook_event_name": "SessionStart", "session_id": "br1", "cwd": str(ext_repo)}),
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(hook_res.returncode, 0, hook_res.stderr)
        json.loads(hook_res.stdout)

        # Enable project-context before linking so gate.link saves summary=True
        pc = _run([sys.executable, "-B", str(self.vault / "vesper.py"), "preferences", "--project-context", "on"], cwd=self.vault, env=self.env)
        self.assertEqual(pc.returncode, 0, pc.stderr)

        # Link external repo through gate.link with explicit test confirmation, confirm bridge serves it
        sys.path.insert(0, str(REPO_ROOT))
        from vesper import gate
        linked = gate.link(self.vault, self.state, ext_repo, "ExtApp", confirm=lambda *a, **kw: "yes")
        self.assertEqual(linked["status"], "linked")

        # Verify English `gate context` invokes bridge.project_block cleanly
        ctx = _run([sys.executable, "-B", str(self.vault / "vesper.py"), "gate", "context", "--json", str(ext_repo)], cwd=self.vault, env=self.env)
        self.assertEqual(ctx.returncode, 0, ctx.stderr)
        self.assertIn(json.loads(ctx.stdout)["status"], ("ready", "empty"))

        bridge_shim = self.vault / ".claude" / "scripts" / "vesper_bridge.py"
        br_res = _run(
            [
                sys.executable, "-B", str(bridge_shim),
                "--vault", str(self.vault),
                "--state", str(self.state),
                "--harness", "claude",
            ],
            cwd=ext_repo,
            env=self.env,
            stdin=json.dumps({"hook_event_name": "SessionStart", "session_id": "br2", "cwd": str(ext_repo), "source": "startup"}),
        )
        self.assertEqual(br_res.returncode, 0, br_res.stderr)
        br_out = json.loads(br_res.stdout)
        self.assertTrue(br_out, "expected bridge to recognize gate link and respond")

        # `gate remove` removes Vesper hook entries from all 3 global configs
        rem = _run([sys.executable, "-B", str(self.vault / "vesper.py"), "gate", "remove", "--json"], cwd=self.vault, env=self.env)
        self.assertEqual(rem.returncode, 0, rem.stderr)
        self.assertEqual(sorted(json.loads(rem.stdout).get("hooks", [])), ["antigravity", "claude", "codex"])
        for cfg_path in (
            self.home / ".claude" / "settings.json",
            self.home / ".codex" / "hooks.json",
            self.home / ".gemini" / "config" / "hooks.json",
        ):
            if cfg_path.exists():
                self.assertNotIn("vesper_bridge.py", cfg_path.read_text(encoding="utf-8"), str(cfg_path))

    def test_gate_json_error_goes_to_stderr(self) -> None:
        self.assertEqual(self._install().returncode, 0)
        res = _run([sys.executable, "-B", str(self.vault / "vesper.py"), "--json", "link"], cwd=self.vault, env=self.env)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout.strip(), "")
        err = json.loads(res.stderr)
        self.assertEqual(err["error"], "refused")

    def test_moved_vault_reconcile_and_rebind(self) -> None:
        self.assertEqual(self._install().returncode, 0)
        _run([sys.executable, "-B", str(self.vault / "vesper.py"), "sync"], cwd=self.vault, env=self.env)
        moved = self.tmp / "vault-moved"
        shutil.move(str(self.vault), str(moved))

        rebind = self._install(moved, self.state, "--rebind-state")
        self.assertEqual(rebind.returncode, 0, rebind.stderr)
        reconcile = _run(
            [
                sys.executable, "-B", str(REPO_ROOT / "vesper" / "install.py"),
                "--vault", str(moved), "--state", str(self.state), "--reconcile-hooks",
            ],
            cwd=REPO_ROOT,
            env=self.env,
        )
        self.assertEqual(reconcile.returncode, 0, reconcile.stderr)
        # Verify idempotent second run
        second = _run(
            [
                sys.executable, "-B", str(REPO_ROOT / "vesper" / "install.py"),
                "--vault", str(moved), "--state", str(self.state), "--reconcile-hooks",
            ],
            cwd=REPO_ROOT,
            env=self.env,
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout)["reconciled_count"], 0)

    def test_pending_install_uninstall_hint_and_jev_fast_gate(self) -> None:
        self.assertEqual(self._install().returncode, 0)
        journal = self.state / "install-journal.json"
        journal.write_text(json.dumps({"direction": "update", "schema": 1}), encoding="utf-8")
        un = self._install(self.vault, self.state, "--uninstall")
        self.assertEqual(un.returncode, 1)
        err = json.loads(un.stderr)
        self.assertIn("install.py", err["message"])
        self.assertNotIn("rollback", err["message"])
        journal.unlink()

        sys.path.insert(0, str(REPO_ROOT))
        from vesper.fastpath import jev_auto_context_enabled
        jev_file = self.state / "jev.json"
        self.assertFalse(jev_auto_context_enabled(self.state))
        jev_file.write_text(json.dumps({"mode": "off", "features": ["auto_context"]}), encoding="utf-8")
        self.assertFalse(jev_auto_context_enabled(self.state))
        jev_file.write_text(json.dumps({"mode": "shadow", "features": ["review"]}), encoding="utf-8")
        self.assertFalse(jev_auto_context_enabled(self.state))
        jev_file.write_text(json.dumps({"mode": "shadow", "features": ["auto_context"]}), encoding="utf-8")
        self.assertTrue(jev_auto_context_enabled(self.state))

        # Detached worker spawn should not emit ResourceWarning under -W default
        hook = self.vault / ".claude" / "scripts" / "vesper_hook.py"
        for payload in (
            {"hook_event_name": "SessionStart", "session_id": "rw-1", "source": "startup"},
            {"hook_event_name": "PostToolUse", "session_id": "rw-1", "tool_name": "Edit", "tool_input": {"file_path": str(self.vault / "memory" / "Core.md")}},
            {"hook_event_name": "Stop", "session_id": "rw-1"},
        ):
            res = _run(
                [sys.executable, "-W", "default", "-B", str(hook), "--vault", str(self.vault), "--state", str(self.state), "--harness", "claude"],
                cwd=self.vault,
                env=self.env,
                stdin=json.dumps(payload),
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn("ResourceWarning", res.stderr, payload["hook_event_name"])


if __name__ == "__main__":
    unittest.main()
