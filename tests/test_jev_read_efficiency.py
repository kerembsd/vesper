"""Focused tests for Jev read efficiency and freshness/fallback safety."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from vesper.core import MemoryStore
from vesper.homepages import cell
import vesper.jev as jev
import vesper.jev_client as jev_client
import vesper.learning as learning
from vesper.sync import SyncEngine


def _write_note(path: Path, body: str, **meta) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["---"]
    for key, value in meta.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif isinstance(value, list):
            rendered = json.dumps(value, ensure_ascii=False)
        else:
            rendered = str(value)
        lines.append(f"{key}: {rendered}")
    lines.append("---")
    lines.append(body)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _enable_jev(state: Path, *, features=("context", "review", "answer", "auto_context")) -> None:
    cfg = dict(jev_client.DEFAULTS, mode="on", features=list(features))
    (state / "jev.json").write_text(json.dumps(cfg), encoding="utf-8")


def _noul_transport(scores=None, *, on_call=None):
    scores = scores or {}

    def transport(endpoint, body, key, timeout):
        if on_call is not None:
            on_call(endpoint, body)
        answers = {}
        for qid, qspec in body["questions"].items():
            qtype = qspec["type"]
            if qtype == "noul":
                answers[qid] = {"type": "noul", "noul": float(scores.get(qid, 0.9))}
            elif qtype == "score":
                answers[qid] = {"type": "score", "score": 2.0, "probabilities": [0.0, 0.0, 1.0]}
            elif qtype == "choice":
                answers[qid] = {
                    "type": "choice",
                    "choice": "supports",
                    "confidence": 0.95,
                    "probabilities": {"supports": 0.95, "contradicts": 0.02, "says_nothing": 0.03},
                }
        return {"answers": answers, "usage": {"input_tokens": 10, "output_tokens": 5}}

    return transport


class JevReadEfficiencyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vesper-test-jev-read-"))
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        self.vault.mkdir()
        self.state.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _sync(self) -> tuple[SyncEngine, MemoryStore]:
        engine = SyncEngine(self.vault, self.state)
        res = engine.sync()
        self.assertEqual(res["status"], "succeeded", res)
        return engine, MemoryStore(self.state, self.vault)

    def _by_source(self, store: MemoryStore) -> dict[str, dict]:
        return {r["source"]: r for r in store._records()}

    def test_auto_context_reuses_decoded_index_in_same_stage_and_skips_post_call_full_scan(self) -> None:
        _write_note(
            self.vault / "knowledge" / "strict-note.md",
            "# Deployment Pipeline\n\nPrimary deployment pipeline uses immutable container builds and canary checks.",
            title="Deployment Pipeline",
            project="alpha",
            visibility="internal",
        )
        _write_note(
            self.vault / "knowledge" / "loose-note.md",
            "# Rollback Checklist\n\nCanary rollback procedures keep the prior artifact warm for rapid recovery.",
            title="Rollback Checklist",
            project="alpha",
            visibility="internal",
        )
        _write_note(
            self.vault / "knowledge" / "private-note.md",
            "# Private Canary\n\nPrivate canary secret notes must never leave the vault.",
            title="Private Canary",
            project="alpha",
            visibility="private",
        )
        for i in range(6):
            _write_note(
                self.vault / "knowledge" / f"filler-{i}.md",
                f"# Unrelated Topic {i}\n\nGeneral garden maintenance and watering calendar note {i}.",
                title=f"Unrelated Topic {i}",
                project="alpha",
                visibility="internal",
            )

        self._sync()
        _enable_jev(self.state)
        store = MemoryStore(self.state, self.vault, read_only=True)
        query = "deployment pipeline canary checks"
        strict_ctx = store.context_for("codex", query, project="alpha", strict=True, budget_chars=4000)
        strict_ids = {r["id"] for r in strict_ctx["records"]}
        self.assertEqual(len(strict_ids), 1)

        loose_rec = self._by_source(store)["knowledge/loose-note.md"]
        self.assertNotIn(loose_rec["id"], strict_ids)

        transport_calls = []
        transport = _noul_transport(on_call=lambda ep, body: transport_calls.append(body))

        with (
            mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-key"}),
            mock.patch.object(store, "_records", wraps=store._records) as records_spy,
            mock.patch.object(learning, "topic_records", wraps=learning.topic_records) as topic_spy,
        ):
            out = jev.auto_context(
                store,
                "codex",
                query,
                strict_ctx,
                budget_chars=4000,
                timeout_cap=5.0,
                transport=transport,
                project="alpha",
            )

        self.assertEqual(len(transport_calls), 1)
        # Only 1 full decode in the pre-call stage (reused for strict check, whole-note candidates,
        # passage pool, and secret scan); post-call recheck uses topic_records instead of _records().
        self.assertEqual(records_spy.call_count, 1)
        self.assertEqual(topic_spy.call_count, 1)
        delivered_ids = {r["id"] for r in out["records"]}
        self.assertIn(loose_rec["id"], delivered_ids)
        private_rec = self._by_source(store)["knowledge/private-note.md"]
        self.assertNotIn(private_rec["id"], delivered_ids)

    def test_eligible_small_ids_uses_topic_records_and_enforces_all_source_checks(self) -> None:
        _write_note(
            self.vault / "knowledge" / "ok.md",
            "# Valid Alpha\n\nActive internal note in alpha.",
            title="Valid Alpha",
            project="alpha",
            status="active",
            visibility="internal",
        )
        _write_note(
            self.vault / "knowledge" / "priv.md",
            "# Private Alpha\n\nPrivate note in alpha.",
            title="Private Alpha",
            project="alpha",
            visibility="private",
        )
        _write_note(
            self.vault / "knowledge" / "untrusted.md",
            "# Untrusted Alpha\n\nUntrusted note in alpha.",
            title="Untrusted Alpha",
            project="alpha",
            trust="untrusted",
            visibility="internal",
        )
        _write_note(
            self.vault / "knowledge" / "other-project.md",
            "# Beta Note\n\nInternal note in beta.",
            title="Beta Note",
            project="beta",
            visibility="internal",
        )
        _write_note(
            self.vault / "knowledge" / "archived.md",
            "# Archived Alpha\n\nArchived note in alpha.",
            title="Archived Alpha",
            project="alpha",
            status="archived",
            visibility="internal",
        )
        stale_path = _write_note(
            self.vault / "knowledge" / "stale.md",
            "# Stale Alpha\n\nOriginal synced content.",
            title="Stale Alpha",
            project="alpha",
            visibility="internal",
        )

        _, store = self._sync()
        by_src = self._by_source(store)
        # Modify stale.md on disk without syncing so its source_sha256 no longer matches.
        stale_path.write_text(stale_path.read_text(encoding="utf-8") + "\nEdited after sync.\n", encoding="utf-8")

        target_ids = {
            by_src["knowledge/ok.md"]["id"],
            by_src["knowledge/priv.md"]["id"],
            by_src["knowledge/untrusted.md"]["id"],
            by_src["knowledge/other-project.md"]["id"],
            by_src["knowledge/archived.md"]["id"],
            by_src["knowledge/stale.md"]["id"],
            "nonexistent-id",
        }

        with (
            mock.patch.object(store, "_records", wraps=store._records) as records_spy,
            mock.patch.object(learning, "topic_records", wraps=learning.topic_records) as topic_spy,
        ):
            eligible = jev._eligible(store, "alpha", ids=target_ids)

        self.assertEqual(records_spy.call_count, 0)
        self.assertEqual(topic_spy.call_count, 1)
        self.assertEqual(set(eligible), {by_src["knowledge/ok.md"]["id"]})

        # Empty id set avoids full scan while still preserving project scope validation.
        with mock.patch.object(store, "_records", wraps=store._records) as empty_records_spy:
            self.assertEqual(jev._eligible(store, "alpha", ids=set()), {})
        self.assertEqual(empty_records_spy.call_count, 0)

    def test_eligible_falls_back_to_full_scan_on_supersession(self) -> None:
        _write_note(
            self.vault / "knowledge" / "old.md",
            "# Old Spec\n\nOld specification text.",
            id="note-old",
            title="Old Spec",
            project="alpha",
            visibility="internal",
        )
        _write_note(
            self.vault / "knowledge" / "keep.md",
            "# Keep Spec\n\nCurrent specification text.",
            id="note-keep",
            title="Keep Spec",
            project="alpha",
            visibility="internal",
        )
        # Even a private superseding note not in `ids` must retire note-old.
        _write_note(
            self.vault / "knowledge" / "private-superseder.md",
            "# Private Replacement\n\nReplaces old spec privately.",
            id="note-priv-replacement",
            title="Private Replacement",
            project="alpha",
            visibility="private",
            supersedes=["note-old"],
        )

        _, store = self._sync()
        with (
            mock.patch.object(store, "_records", wraps=store._records) as records_spy,
            mock.patch.object(learning, "topic_records", wraps=learning.topic_records) as topic_spy,
        ):
            eligible = jev._eligible(store, "alpha", ids={"note-old", "note-keep"})

        self.assertEqual(topic_spy.call_count, 1)
        self.assertEqual(records_spy.call_count, 1)
        self.assertEqual(set(eligible), {"note-keep"})

    def test_eligible_falls_back_when_unverified_invalidated_or_unavailable(self) -> None:
        # 1. Direct ingest without sync has no verified learning_map_epoch -> falls back.
        note_path = _write_note(
            self.vault / "knowledge" / "direct.md",
            "# Direct Note\n\nIngested directly without sync.",
            title="Direct Note",
            project="alpha",
            visibility="internal",
        )
        store = MemoryStore(self.state, self.vault)
        rec = store.ingest(
            {
                "id": "direct-1",
                "source": "knowledge/direct.md",
                "title": "Direct Note",
                "project": "alpha",
                "text": note_path.read_text(encoding="utf-8"),
            }
        )
        with mock.patch.object(store, "_records", wraps=store._records) as records_spy:
            eligible = jev._eligible(store, "alpha", ids={rec["id"]})
        self.assertEqual(records_spy.call_count, 1)
        self.assertEqual(set(eligible), {"direct-1"})

        # 2. Sync verifies the map, then a direct update_task triggers SQLite invalidation -> falls back.
        _, synced_store = self._sync()
        by_src = self._by_source(synced_store)
        synced_id = by_src["knowledge/direct.md"]["id"]
        synced_rev = by_src["knowledge/direct.md"]["revision"]
        synced_store.update_task(synced_id, synced_rev, {"visibility": "private"})
        with mock.patch.object(synced_store, "_records", wraps=synced_store._records) as inv_spy:
            after_priv = jev._eligible(synced_store, "alpha", ids={synced_id})
        self.assertEqual(inv_spy.call_count, 1)
        self.assertEqual(after_priv, {})

        # 3. Sync again so map is verified, then simulate topic_records returning None or missing import.
        _, synced_store = self._sync()
        with (
            mock.patch.object(synced_store, "_records", wraps=synced_store._records) as none_spy,
            mock.patch.object(learning, "topic_records", return_value=None),
        ):
            res = jev._eligible(synced_store, "alpha", ids={synced_id})
        self.assertEqual(none_spy.call_count, 1)
        self.assertEqual(set(res), {synced_id})

        # 4. Defensive fallback if topic_records unexpectedly returns a record carrying supersedes.
        fake_row = dict(by_src["knowledge/direct.md"], supersedes=["other-id"])
        with (
            mock.patch.object(synced_store, "_records", wraps=synced_store._records) as def_spy,
            mock.patch.object(learning, "topic_records", return_value=[fake_row]),
        ):
            res = jev._eligible(synced_store, "alpha", ids={synced_id})
        self.assertEqual(def_spy.call_count, 1)
        self.assertEqual(set(res), {synced_id})

    def test_auto_context_does_not_reuse_snapshot_across_advisor_call_or_guard(self) -> None:
        _write_note(
            self.vault / "knowledge" / "strict-note.md",
            "# Deployment Pipeline\n\nPrimary deployment pipeline uses immutable container builds and canary checks.",
            id="strict-1",
            title="Deployment Pipeline",
            project="alpha",
            visibility="internal",
        )
        loose_path = _write_note(
            self.vault / "knowledge" / "loose-note.md",
            "# Rollback Checklist\n\nCanary rollback procedures keep the prior artifact warm for rapid recovery.",
            id="loose-1",
            title="Rollback Checklist",
            project="alpha",
            visibility="internal",
        )
        self._sync()
        _enable_jev(self.state)
        store = MemoryStore(self.state, self.vault)
        query = "deployment pipeline canary checks"
        strict_ctx = store.context_for("codex", query, project="alpha", strict=True, budget_chars=4000)

        # Case A: loose file is modified on disk DURING the advisor call -> post-call check rejects rescue.
        mutated_a = []

        def mutate_on_disk(_endpoint, _body):
            mutated_a.append(True)
            loose_path.write_text(loose_path.read_text(encoding="utf-8") + "\nMutated mid-call.\n", encoding="utf-8")

        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-key"}):
            out = jev.auto_context(
                store,
                "codex",
                query,
                strict_ctx,
                budget_chars=4000,
                timeout_cap=5.0,
                transport=_noul_transport(on_call=mutate_on_disk),
                project="alpha",
            )
        self.assertEqual(mutated_a, [True])
        self.assertNotIn("loose-1", {r["id"] for r in out["records"]})

        # Restore and re-sync for Case B: a superseding note is synced DURING the advisor call.
        engine, store = self._sync()
        strict_ctx = store.context_for("codex", query, project="alpha", strict=True, budget_chars=4000)
        mutated_b = []

        def supersede_mid_call(_endpoint, _body):
            mutated_b.append(True)
            _write_note(
                self.vault / "knowledge" / "superseder.md",
                "# Newer Rollback\n\nSupersedes loose-1 mid-call.",
                id="loose-2",
                title="Newer Rollback",
                project="alpha",
                visibility="internal",
                supersedes=["loose-1"],
            )
            res = engine.sync()
            self.assertEqual(res["status"], "succeeded", res)

        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-key"}):
            out2 = jev.auto_context(
                store,
                "codex",
                query,
                strict_ctx,
                budget_chars=4000,
                timeout_cap=5.0,
                transport=_noul_transport(on_call=supersede_mid_call),
                project="alpha",
            )
        self.assertEqual(mutated_b, [True])
        self.assertNotIn("loose-1", {r["id"] for r in out2["records"]})

        # Case C: _source_guard checks fresh state right before dispatch and blocks on change.
        by_src = self._by_source(store)
        strict_rec = by_src["knowledge/strict-note.md"]
        guard = jev._source_guard(store, [strict_rec], "alpha")
        self.assertTrue(guard())
        store.update_task(strict_rec["id"], strict_rec["revision"], {"remote_allowed": False})
        self.assertFalse(guard())

    def test_review_candidate_and_verify_answer_avoid_full_scans_and_recheck_fresh(self) -> None:
        quote = "Canary rollback procedures keep the prior artifact warm."
        target_path = _write_note(
            self.vault / "knowledge" / "target.md",
            f"# Rollback Policy\n\n{quote}",
            id="target-1",
            title="Rollback Policy",
            project="alpha",
            visibility="internal",
        )
        for i in range(8):
            _write_note(
                self.vault / "knowledge" / f"extra-{i}.md",
                f"# Extra Note {i}\n\nUnrelated reference text {i}.",
                id=f"extra-{i}",
                title=f"Extra Note {i}",
                project="alpha",
                visibility="internal",
            )
        _, store = self._sync()
        _enable_jev(self.state)
        target_rec = self._by_source(store)["knowledge/target.md"]

        proposal = {
            "status": "proposed",
            "project": "alpha",
            "claim": "Rollback procedures keep the prior artifact warm.",
            "evidence": [
                {
                    "record_id": target_rec["id"],
                    "source_sha256": target_rec["source_sha256"],
                    "quote": quote,
                }
            ],
        }
        with (
            mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-key"}),
            mock.patch.object(store, "_records", wraps=store._records) as records_spy,
            mock.patch.object(learning, "topic_records", wraps=learning.topic_records) as topic_spy,
        ):
            review = jev.review_candidate(store, proposal, project="alpha", transport=_noul_transport())
        self.assertFalse(review["jev"]["degraded"])
        self.assertEqual(records_spy.call_count, 0)
        # Called twice: once pre-call and once fresh post-call.
        self.assertEqual(topic_spy.call_count, 2)

        claims = [
            {
                "text": "Rollback keeps the prior artifact warm.",
                "citations": [
                    {
                        "record_id": target_rec["id"],
                        "source_sha256": target_rec["source_sha256"],
                        "quote": quote,
                    }
                ],
            }
        ]
        with (
            mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-key"}),
            mock.patch.object(store, "_records", wraps=store._records) as records_spy,
            mock.patch.object(learning, "topic_records", wraps=learning.topic_records) as topic_spy,
        ):
            verified = jev.verify_answer(store, claims, project="alpha", transport=_noul_transport())
        self.assertEqual(verified["claims"][0]["verdict"], "supported")
        self.assertEqual(records_spy.call_count, 0)
        self.assertEqual(topic_spy.call_count, 2)

        # Mutating the cited source mid-call must be caught by the post-call recheck.
        mutated = []

        def mutate_target(_endpoint, _body):
            mutated.append(True)
            target_path.write_text(target_path.read_text(encoding="utf-8") + "\nChanged during verify.\n", encoding="utf-8")

        fresh_claims = [
            {
                "text": "Prior artifacts remain warm for rollback.",
                "citations": claims[0]["citations"],
            }
        ]
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-key"}):
            degraded = jev.verify_answer(
                store,
                fresh_claims,
                project="alpha",
                transport=_noul_transport(on_call=mutate_target),
            )
        self.assertEqual(mutated, [True])
        self.assertEqual(degraded["claims"][0]["verdict"], "degraded")
        self.assertIn("source_or_configuration_changed", degraded["claims"][0]["diagnostics"])

    def test_homepage_dependency_checks_preserved_in_eligible_and_source_guard(self) -> None:
        dep_path = _write_note(
            self.vault / "knowledge" / "dep.md",
            "# Dependency\n\nDeployment status is active.",
            id="dep-1",
            title="Dependency",
            project="alpha",
            visibility="internal",
            facts='{"phase": "green"}',
        )
        home_body = "# Alpha Home\n\nPhase: " + cell("knowledge/dep.md", "dep-1", "facts.phase", "green")
        _write_note(
            self.vault / "knowledge" / "home.md",
            home_body,
            id="home-1",
            title="Alpha Home",
            project="alpha",
            visibility="internal",
            workspace_homepage=True,
        )
        _, store = self._sync()
        eligible = jev._eligible(store, "alpha", ids={"home-1"})
        self.assertIn("home-1", eligible)
        home_rec = eligible["home-1"]
        self.assertIn("homepage_dependencies", home_rec)

        guard = jev._source_guard(store, [home_rec], "alpha")
        self.assertTrue(guard())

        # Editing the dependency file without syncing must invalidate both _eligible and _source_guard.
        dep_path.write_text(dep_path.read_text(encoding="utf-8") + "\nDependency edited.\n", encoding="utf-8")
        self.assertEqual(jev._eligible(store, "alpha", ids={"home-1"}), {})
        self.assertFalse(guard())

    def test_auto_context_respects_overridden_store_candidates(self) -> None:
        _write_note(
            self.vault / "knowledge" / "strict-note.md",
            "# Deployment Pipeline\n\nPrimary deployment pipeline uses immutable container builds and canary checks.",
            id="strict-1",
            title="Deployment Pipeline",
            project="alpha",
            visibility="internal",
        )
        _write_note(
            self.vault / "knowledge" / "loose-note.md",
            "# Rollback Checklist\n\nCanary rollback procedures keep the prior artifact warm for rapid recovery.",
            id="loose-1",
            title="Rollback Checklist",
            project="alpha",
            visibility="internal",
        )
        _, store = self._sync()
        _enable_jev(self.state)
        query = "deployment pipeline canary checks"
        strict_ctx = store.context_for("codex", query, project="alpha", strict=True, budget_chars=4000)

        with (
            mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-key"}),
            mock.patch.object(store, "candidates", wraps=store.candidates) as cand_spy,
        ):
            jev.auto_context(
                store,
                "codex",
                query,
                strict_ctx,
                budget_chars=4000,
                timeout_cap=5.0,
                transport=_noul_transport(),
                project="alpha",
            )
        self.assertEqual(cand_spy.call_count, 1)


if __name__ == "__main__":
    unittest.main()
