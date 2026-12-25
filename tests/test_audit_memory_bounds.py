from collections import Counter
import heapq
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from vesper import audit


TYPE_PRIORITY = {
    'status_contradiction': 0,
    'near_duplicate': 1,
    'substantial_overlap': 2,
}


def _reference_audit(
    candidates: list[dict],
    evaluate_fn,
    *,
    target_path: str | None = None,
    threshold: float = 0.60,
    min_shared: int = 5,
    limit: int = 20,
) -> dict:
    findings = []
    pairs_compared = 0
    linked_pairs_skipped = 0
    template_pairs_skipped = 0

    if target_path is not None:
        target_candidate = next(c for c in candidates if c['path'] == target_path)
        for c in candidates:
            if c['path'] == target_candidate['path']:
                continue
            pairs_compared += 1
            f = evaluate_fn(target_candidate, c, threshold=threshold, min_shared=min_shared)
            if f is audit._LINKED_PAIR:
                linked_pairs_skipped += 1
            elif f is audit._TEMPLATE_PAIR:
                template_pairs_skipped += 1
            elif f:
                findings.append(f)
    else:
        token_to_cand = {}
        for idx, c in enumerate(candidates):
            for t in c['tokens']:
                token_to_cand.setdefault(t, []).append(idx)

        for i, c in enumerate(candidates):
            shared_with = Counter()
            for t in c['tokens']:
                for j in token_to_cand.get(t, []):
                    if j > i:
                        shared_with[j] += 1
            for j, count in shared_with.items():
                if count >= min_shared:
                    pairs_compared += 1
                    f = evaluate_fn(candidates[i], candidates[j], threshold=threshold, min_shared=min_shared)
                    if f is audit._LINKED_PAIR:
                        linked_pairs_skipped += 1
                    elif f is audit._TEMPLATE_PAIR:
                        template_pairs_skipped += 1
                    elif f:
                        findings.append(f)

    findings.sort(key=lambda item: (TYPE_PRIORITY.get(item['type'], 3), -item['overlap']))
    findings = findings[:limit]

    return {
        'pairs_compared': pairs_compared,
        'linked_pairs_skipped': linked_pairs_skipped,
        'template_pairs_skipped': template_pairs_skipped,
        'findings': findings,
    }


def _run_audit(
    candidates: list[dict],
    evaluate_fn,
    *,
    target_file: str | None = None,
    threshold: float = 0.60,
    min_shared: int = 5,
    limit: int = 20,
) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        if target_file is not None:
            target_path = vault / target_file
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text('# target\n', encoding='utf-8')
        with (
            patch.object(audit, 'scan_audit_candidates', return_value=list(candidates)),
            patch.object(audit, 'resolve_supersedes', side_effect=lambda records: (set(),)),
            patch.object(audit, '_resolve_links', side_effect=lambda pool: None),
            patch.object(audit, '_evaluate_pair', side_effect=evaluate_fn),
        ):
            return audit.audit_memory(
                vault,
                target_file=target_file,
                threshold=threshold,
                min_shared=min_shared,
                limit=limit,
            )


def _make_candidate(idx: int, tokens) -> dict:
    return {
        'id': f'note-{idx}',
        'path': f'n{idx}.md',
        'supersedes': [],
        'tokens': tokens,
    }


class TestAuditMemoryBounds(unittest.TestCase):
    def test_global_reference_equivalence_and_counters(self) -> None:
        rng = random.Random(42)
        base_tokens = [f'tok-{k}' for k in range(10)]
        candidates = []
        for idx in range(18):
            if idx < 12:
                # Guarantee >= min_shared overlap among the first 12 notes,
                # including duplicate tokens in one note to confirm no duplicate pair checks.
                toks = list(base_tokens[:6]) + ([base_tokens[0]] if idx == 0 else [])
            elif idx < 15:
                toks = base_tokens[:3] + [f'uniq-{idx}-{k}' for k in range(4)]
            else:
                toks = base_tokens[4:10]
            candidates.append(_make_candidate(idx, toks))

        kinds = (
            'status_contradiction',
            'near_duplicate',
            'substantial_overlap',
            'unknown_kind',
        )
        overlaps = (0.60, 0.70, 0.80, 0.80, 0.90)
        outcomes = {}
        for i in range(len(candidates)):
            for j in range(i + 1, len(candidates)):
                pair = (candidates[i]['id'], candidates[j]['id'])
                roll = rng.random()
                if roll < 0.12:
                    outcomes[pair] = audit._LINKED_PAIR
                elif roll < 0.24:
                    outcomes[pair] = audit._TEMPLATE_PAIR
                elif roll < 0.36:
                    outcomes[pair] = None
                else:
                    outcomes[pair] = {
                        'type': rng.choice(kinds),
                        'overlap': rng.choice(overlaps),
                        'pair': pair,
                    }

        def ref_eval(a, b, *, threshold, min_shared):
            return outcomes[(a['id'], b['id'])]

        for limit in (0, 1, 2, 3, 5, 10, 25, 1000):
            seen_pairs = set()

            def checked_eval(a, b, *, threshold, min_shared):
                pair = (a['id'], b['id'])
                self.assertNotIn(pair, seen_pairs)
                seen_pairs.add(pair)
                return outcomes[pair]

            expected = _reference_audit(candidates, ref_eval, min_shared=5, limit=limit)
            actual = _run_audit(candidates, checked_eval, min_shared=5, limit=limit)

            self.assertEqual(actual['findings'], expected['findings'], f'limit={limit}')
            self.assertEqual(actual['pairs_compared'], expected['pairs_compared'], f'limit={limit}')
            self.assertEqual(actual['linked_pairs_skipped'], expected['linked_pairs_skipped'], f'limit={limit}')
            self.assertEqual(actual['template_pairs_skipped'], expected['template_pairs_skipped'], f'limit={limit}')
            self.assertEqual(actual['notes_scanned'], len(candidates))
            self.assertEqual(len(seen_pairs), expected['pairs_compared'])

    def test_targeted_reference_equivalence_and_counters(self) -> None:
        rng = random.Random(1337)
        candidates = [_make_candidate(idx, {f't{k}' for k in range(6)}) for idx in range(20)]
        kinds = (
            'status_contradiction',
            'near_duplicate',
            'substantial_overlap',
            'unknown_kind',
        )
        overlaps = (0.65, 0.75, 0.75, 0.85, 0.95)
        outcomes = {}
        for idx in range(1, len(candidates)):
            pair = (candidates[0]['id'], candidates[idx]['id'])
            if idx % 6 == 0:
                outcomes[pair] = audit._LINKED_PAIR
            elif idx % 6 == 1:
                outcomes[pair] = audit._TEMPLATE_PAIR
            elif idx % 6 == 2:
                outcomes[pair] = None
            else:
                outcomes[pair] = {
                    'type': rng.choice(kinds),
                    'overlap': rng.choice(overlaps),
                    'pair': pair,
                }

        def eval_fn(a, b, *, threshold, min_shared):
            return outcomes[(a['id'], b['id'])]

        for limit in (0, 1, 2, 4, 8, 50):
            expected = _reference_audit(
                candidates,
                eval_fn,
                target_path='n0.md',
                min_shared=5,
                limit=limit,
            )
            actual = _run_audit(
                candidates,
                eval_fn,
                target_file='n0.md',
                min_shared=5,
                limit=limit,
            )

            self.assertEqual(actual['target'], 'n0.md')
            self.assertEqual(actual['pairs_compared'], len(candidates) - 1)
            self.assertEqual(actual['findings'], expected['findings'], f'limit={limit}')
            self.assertEqual(actual['linked_pairs_skipped'], expected['linked_pairs_skipped'], f'limit={limit}')
            self.assertEqual(actual['template_pairs_skipped'], expected['template_pairs_skipped'], f'limit={limit}')

    def test_stable_tie_ordering_global_and_targeted(self) -> None:
        # Targeted path: later higher-ranked items must evict later ties before earlier ties.
        targeted_candidates = [_make_candidate(idx, {f't{k}' for k in range(5)}) for idx in range(7)]
        targeted_outcomes = {
            ('note-0', 'note-1'): {'type': 'near_duplicate', 'overlap': 0.75, 'label': 'tie-1'},
            ('note-0', 'note-2'): {'type': 'near_duplicate', 'overlap': 0.75, 'label': 'tie-2'},
            ('note-0', 'note-3'): {'type': 'near_duplicate', 'overlap': 0.75, 'label': 'tie-3'},
            ('note-0', 'note-4'): {'type': 'near_duplicate', 'overlap': 0.90, 'label': 'high-dup'},
            ('note-0', 'note-5'): {'type': 'status_contradiction', 'overlap': 0.60, 'label': 'contra'},
            ('note-0', 'note-6'): {'type': 'near_duplicate', 'overlap': 0.75, 'label': 'tie-4'},
        }
        expected_labels = ['contra', 'high-dup', 'tie-1', 'tie-2', 'tie-3', 'tie-4']

        def targeted_eval(a, b, *, threshold, min_shared):
            return targeted_outcomes[(a['id'], b['id'])]

        for limit in range(len(expected_labels) + 2):
            actual = _run_audit(targeted_candidates, targeted_eval, target_file='n0.md', limit=limit)
            self.assertEqual(
                [item['label'] for item in actual['findings']],
                expected_labels[:limit],
                f'targeted limit={limit}',
            )

        # Global path: same discovery-order tie eviction across all pairs of 4 notes.
        global_candidates = [_make_candidate(idx, {f't{k}' for k in range(5)}) for idx in range(4)]
        global_outcomes = {
            ('note-0', 'note-1'): {'type': 'near_duplicate', 'overlap': 0.75, 'label': 'tie-1'},
            ('note-0', 'note-2'): {'type': 'near_duplicate', 'overlap': 0.75, 'label': 'tie-2'},
            ('note-0', 'note-3'): {'type': 'near_duplicate', 'overlap': 0.75, 'label': 'tie-3'},
            ('note-1', 'note-2'): {'type': 'near_duplicate', 'overlap': 0.90, 'label': 'high-dup'},
            ('note-1', 'note-3'): {'type': 'status_contradiction', 'overlap': 0.60, 'label': 'contra'},
            ('note-2', 'note-3'): {'type': 'near_duplicate', 'overlap': 0.75, 'label': 'tie-4'},
        }

        def global_eval(a, b, *, threshold, min_shared):
            return global_outcomes[(a['id'], b['id'])]

        for limit in range(len(expected_labels) + 2):
            actual = _run_audit(global_candidates, global_eval, limit=limit)
            self.assertEqual(
                [item['label'] for item in actual['findings']],
                expected_labels[:limit],
                f'global limit={limit}',
            )

        # Equal overlap across different types must strictly follow type priority.
        prio_outcomes = {
            ('note-0', 'note-1'): {'type': 'unknown_type', 'overlap': 0.80, 'label': 'unknown'},
            ('note-0', 'note-2'): {'type': 'substantial_overlap', 'overlap': 0.80, 'label': 'sub'},
            ('note-0', 'note-3'): {'type': 'near_duplicate', 'overlap': 0.80, 'label': 'dup'},
            ('note-1', 'note-2'): {'type': 'status_contradiction', 'overlap': 0.80, 'label': 'contra'},
            ('note-1', 'note-3'): None,
            ('note-2', 'note-3'): None,
        }

        def prio_eval(a, b, *, threshold, min_shared):
            return prio_outcomes[(a['id'], b['id'])]

        for limit in range(5):
            actual = _run_audit(global_candidates, prio_eval, limit=limit)
            self.assertEqual(
                [item['label'] for item in actual['findings']],
                ['contra', 'dup', 'sub', 'unknown'][:limit],
            )

    def test_limit_zero_counts_all_pairs_without_heap_entries(self) -> None:
        candidates = [_make_candidate(idx, {f't{k}' for k in range(5)}) for idx in range(8)]

        def eval_fn(a, b, *, threshold, min_shared):
            idx_sum = int(a['id'].split('-')[1]) + int(b['id'].split('-')[1])
            if idx_sum % 4 == 0:
                return audit._LINKED_PAIR
            if idx_sum % 4 == 1:
                return audit._TEMPLATE_PAIR
            return {
                'type': 'near_duplicate',
                'overlap': 0.80,
                'pair': (a['id'], b['id']),
            }

        for target_file in (None, 'n0.md'):
            full = _run_audit(candidates, eval_fn, target_file=target_file, limit=100)
            heap_ops = 0
            real_push = heapq.heappush
            real_replace = heapq.heapreplace

            def counting_push(heap, item):
                nonlocal heap_ops
                heap_ops += 1
                return real_push(heap, item)

            def counting_replace(heap, item):
                nonlocal heap_ops
                heap_ops += 1
                return real_replace(heap, item)

            with (
                patch('heapq.heappush', side_effect=counting_push),
                patch('heapq.heapreplace', side_effect=counting_replace),
            ):
                zero = _run_audit(candidates, eval_fn, target_file=target_file, limit=0)

            self.assertEqual(zero['findings'], [])
            self.assertEqual(heap_ops, 0)
            self.assertEqual(zero['pairs_compared'], full['pairs_compared'])
            self.assertEqual(zero['linked_pairs_skipped'], full['linked_pairs_skipped'])
            self.assertEqual(zero['template_pairs_skipped'], full['template_pairs_skipped'])
            self.assertGreater(full['pairs_compared'], 0)
            self.assertGreater(full['linked_pairs_skipped'], 0)
            self.assertGreater(full['template_pairs_skipped'], 0)

    def test_heap_size_bounded_by_limit(self) -> None:

        candidates = [_make_candidate(idx, {f't{k}' for k in range(5)}) for idx in range(25)]

        def eval_fn(a, b, *, threshold, min_shared):
            i = int(a['id'].split('-')[1])
            j = int(b['id'].split('-')[1])
            kind = 'status_contradiction' if (i + j) % 17 == 0 else 'near_duplicate'
            return {
                'type': kind,
                'overlap': 0.60 + ((i * 7 + j * 13) % 40) / 100.0,
                'pair': (a['id'], b['id']),
            }

        limit = 5
        max_heap_len = 0
        real_push = heapq.heappush
        real_replace = heapq.heapreplace

        def tracked_push(heap, item):
            nonlocal max_heap_len
            real_push(heap, item)
            if len(heap) > max_heap_len:
                max_heap_len = len(heap)

        def tracked_replace(heap, item):
            nonlocal max_heap_len
            res = real_replace(heap, item)
            if len(heap) > max_heap_len:
                max_heap_len = len(heap)
            return res

        expected = _reference_audit(candidates, eval_fn, limit=limit)
        with (
            patch('heapq.heappush', side_effect=tracked_push),
            patch('heapq.heapreplace', side_effect=tracked_replace),
        ):
            actual = _run_audit(candidates, eval_fn, limit=limit)

        self.assertEqual(actual['pairs_compared'], 300)
        self.assertEqual(max_heap_len, limit)
        self.assertEqual(actual['findings'], expected['findings'])


if __name__ == '__main__':
    unittest.main()
