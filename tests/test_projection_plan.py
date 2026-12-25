import hashlib
import json
import sqlite3
import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

from vesper import projections


def _hash_value(value):
    raw = value.encode('utf-8') if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()[:16]


class _FakeEngine:
    def __init__(self, root, *, render=None):
        self.root = Path(root)
        self._render = render or self._default_render

    @staticmethod
    def _default_render(meta, body):
        gen = 'true' if meta.get('generated') is True else 'false'
        kind = meta.get('kind', '')
        return f'---\ngenerated: {gen}\nkind: {kind}\n---\n\n{body}'

    def projection_helpers(self):
        return _hash_value, None, self._render

    def _path(self, relative):
        path = self.root / relative
        if path.is_symlink():
            raise ValueError(f'symlink not allowed: {relative}')
        return path


def _make_db(events):
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE receipts (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
    for event in events:
        db.execute('INSERT INTO receipts (id, payload) VALUES (?, ?)', (event['event_id'], json.dumps(event)))
    return db


def _write_receipt_file(root, event_id):
    receipts_dir = Path(root) / 'receipts'
    receipts_dir.mkdir(parents=True, exist_ok=True)
    path = receipts_dir / (_hash_value(event_id) + '.md')
    path.write_text('# receipt\n', encoding='utf-8')
    return path


class TestReceiptViewPlan(unittest.TestCase):
    def test_plan_returns_placeholders_without_rendering_or_privacy_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = [
                {
                    'event_id': 'evt[alpha]|beta#gamma',
                    'created_at': '2026-01-01T10:00:00Z',
                    'summary': 'Secret summary with /<project>/ placeholder',
                    'refs': ['private/secret.md'],
                },
                {
                    'event_id': 'evt-second',
                    'created_at': '2026-01-02T12:00:00Z',
                    'summary': 'Another secret summary',
                    'refs': [],
                },
            ]
            for event in events:
                _write_receipt_file(tmp, event['event_id'])
            db = _make_db(events)
            self.addCleanup(db.close)

            def _fail(*args, **kwargs):
                raise AssertionError('unexpected call during plan_only')

            engine = _FakeEngine(tmp, render=_fail)
            warnings = []
            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='flat'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=[]),
                mock.patch.object(projections, '_local_zone', return_value=timezone.utc),
                mock.patch.object(projections, '_hidden_ref_sources', side_effect=_fail),
                mock.patch.object(projections, 'protected_receipt_refs', side_effect=_fail),
                mock.patch.object(projections, 'external_work_reason', side_effect=_fail),
                mock.patch.object(projections, '_literal_path_placeholders', side_effect=_fail),
                mock.patch.object(projections, '_receipt_link', side_effect=_fail),
                mock.patch.object(projections, '_missing_receipt_link', side_effect=_fail),
                mock.patch.object(projections, '_receipt_alias', side_effect=_fail),
            ):
                plan = projections.receipt_view_plan(engine, db, warnings)

            self.assertEqual(
                list(plan.items()),
                [
                    ('daily/2026-01-01.md', ''),
                    ('daily/2026-01-02.md', ''),
                    ('knowledge/outcomes.md', ''),
                ],
            )
            self.assertEqual(warnings, [])
            for content in plan.values():
                self.assertNotIn('Secret summary', content)
                self.assertNotIn('evt[alpha]', content)

    def test_plan_matches_full_render_paths_and_warnings_for_mixed_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            daily_dir = root / 'daily'
            daily_dir.mkdir()
            # Untracked human daily note must be omitted from desired paths.
            (daily_dir / '2026-01-02.md').write_text('# Personal journal\n', encoding='utf-8')
            # Untracked generated receipt-index daily note must be included.
            (daily_dir / '2026-01-03.md').write_text(
                '---\ngenerated: true\nkind: receipt-index\n---\n\n# Recorded outcomes\n',
                encoding='utf-8',
            )
            # Tracked daily note without frontmatter on disk must still be included.
            (daily_dir / '2026-01-04.md').write_text('edited tracked content\n', encoding='utf-8')

            events = [
                {
                    'event_id': 'a-late-missing',
                    'created_at': '2026-01-01T15:00:00Z',
                    'summary': 'Later missing receipt',
                    'refs': [],
                },
                {
                    'event_id': 'b-early-missing',
                    'created_at': '2026-01-01T08:00:00Z',
                    'summary': 'Earlier missing receipt',
                    'refs': [],
                },
                {
                    'event_id': 'c-present[alias]|x#y^z',
                    'created_at': '2026-01-01T12:00:00Z',
                    'summary': 'Check /<project>/ and `/<keep>/`',
                    'refs': [],
                },
                {
                    'event_id': 'd-human-day-missing',
                    'created_at': '2026-01-02T09:00:00Z',
                    'summary': 'Receipt on human daily day',
                    'refs': [],
                },
                {
                    'event_id': 'e-generated-day',
                    'created_at': '2026-01-03T09:00:00Z',
                    'summary': 'Receipt on generated daily day',
                    'refs': [],
                },
                {
                    'event_id': 'f-tracked-day',
                    'created_at': '2026-01-04T09:00:00Z',
                    'summary': 'Receipt on tracked daily day',
                    'refs': [],
                },
                {
                    'event_id': 'g-undated-missing',
                    'created_at': '',
                    'summary': 'Undated receipt',
                    'refs': [],
                },
                {
                    'event_id': 'h-invalid-date-missing',
                    'created_at': '2026-13-45',
                    'summary': 'Bad date receipt',
                    'refs': [],
                },
            ]
            for present_id in ('c-present[alias]|x#y^z', 'e-generated-day', 'f-tracked-day'):
                _write_receipt_file(tmp, present_id)

            db = _make_db(events)
            self.addCleanup(db.close)
            engine = _FakeEngine(tmp)

            plan_warnings = []
            full_warnings = []
            tracked_rows = [('daily/2026-01-04.md', 'old-hash')]
            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='flat'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=tracked_rows),
                mock.patch.object(projections, '_local_zone', return_value=timezone.utc),
                mock.patch.object(projections, '_hidden_ref_sources', return_value=set()),
                mock.patch.object(projections, 'protected_receipt_refs', return_value={}),
                mock.patch.object(projections, 'external_work_reason', return_value=None),
            ):
                plan = projections.receipt_view_plan(engine, db, plan_warnings)
                full = projections._receipt_view_contents(engine, db, full_warnings)

            self.assertEqual(list(plan.keys()), list(full.keys()))
            self.assertEqual(
                list(plan.keys()),
                [
                    'daily/2026-01-01.md',
                    'daily/2026-01-03.md',
                    'daily/2026-01-04.md',
                    'knowledge/outcomes.md',
                ],
            )
            self.assertTrue(all(value == '' for value in plan.values()))
            self.assertEqual(plan_warnings, full_warnings)

            expected_sources = [
                'receipts/' + _hash_value('h-invalid-date-missing') + '.md',
                'receipts/' + _hash_value('b-early-missing') + '.md',
                'receipts/' + _hash_value('a-late-missing') + '.md',
                'receipts/' + _hash_value('d-human-day-missing') + '.md',
            ]
            self.assertEqual([w['source'] for w in plan_warnings], expected_sources)
            self.assertEqual(plan_warnings[0]['reason'], 'unreadable receipt created_at; omitted from daily/')
            self.assertTrue(all(w.get('kind') == 'missing_receipt_source' for w in plan_warnings[1:]))

            # Verify full rendering still handles aliases, path placeholders, and missing links.
            self.assertIn('c-present alias x y z', full['daily/2026-01-01.md'])
            self.assertIn('/&lt;project&gt;/', full['daily/2026-01-01.md'])
            self.assertIn('`/<keep>/`', full['daily/2026-01-01.md'])
            self.assertIn('file missing on disk', full['daily/2026-01-01.md'])

    def test_plan_all_human_dailies_still_plans_outcomes_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            daily_dir = Path(tmp) / 'daily'
            daily_dir.mkdir()
            (daily_dir / '2026-02-01.md').write_text('Human note\n', encoding='utf-8')
            (daily_dir / '2026-02-02.md').write_bytes(b'\xff\xfeinvalid-utf8')

            events = [
                {'event_id': 'e1', 'created_at': '2026-02-01T10:00:00Z', 'summary': 's1', 'refs': []},
                {'event_id': 'e2', 'created_at': '2026-02-02T10:00:00Z', 'summary': 's2', 'refs': []},
            ]
            for event in events:
                _write_receipt_file(tmp, event['event_id'])
            db = _make_db(events)
            self.addCleanup(db.close)
            engine = _FakeEngine(tmp)
            warnings = []

            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='flat'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=[]),
                mock.patch.object(projections, '_local_zone', return_value=timezone.utc),
            ):
                plan = projections.receipt_view_plan(engine, db, warnings)

            self.assertEqual(plan, {'knowledge/outcomes.md': ''})
            self.assertEqual(warnings, [])

    def test_plan_symlink_daily_warns_and_omits_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            daily_dir = root / 'daily'
            daily_dir.mkdir()
            target = root / 'outside.md'
            target.write_text('target\n', encoding='utf-8')
            (daily_dir / '2026-03-01.md').symlink_to(target)

            events = [{'event_id': 'e1', 'created_at': '2026-03-01T10:00:00Z', 'summary': 's1', 'refs': []}]
            _write_receipt_file(tmp, 'e1')
            db = _make_db(events)
            self.addCleanup(db.close)
            engine = _FakeEngine(tmp)
            warnings = []

            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='flat'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=[('daily/2026-03-01.md', 'h')]),
                mock.patch.object(projections, '_local_zone', return_value=timezone.utc),
            ):
                plan = projections.receipt_view_plan(engine, db, warnings)

            self.assertEqual(plan, {'knowledge/outcomes.md': ''})
            self.assertEqual(len(warnings), 1)
            self.assertEqual(warnings[0]['source'], 'daily/2026-03-01.md')
            self.assertIn('symlink not allowed', warnings[0]['reason'])

    def test_plan_layout_off_returns_empty_without_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = [
                {'event_id': 'bad', 'created_at': 'not-a-date', 'summary': 'x', 'refs': []},
                {'event_id': 'ok', 'created_at': '2026-04-01T10:00:00Z', 'summary': 'y', 'refs': []},
            ]
            db = _make_db(events)
            self.addCleanup(db.close)
            engine = _FakeEngine(tmp)
            warnings = []

            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='off'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=[]),
                mock.patch.object(projections, '_local_zone', return_value=timezone.utc),
            ):
                plan = projections.receipt_view_plan(engine, db, warnings)
                included = projections._receipt_view_contents(
                    engine, db, include_human_daily=True, plan_only=True
                )

            self.assertEqual(plan, {})
            self.assertEqual(warnings, [])
            self.assertEqual(included, {'daily/2026-04-01.md': '', 'knowledge/outcomes.md': ''})

    def test_plan_present_receipts_error_skips_missing_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = [{'event_id': 'e1', 'created_at': '2026-05-01T10:00:00Z', 'summary': 's1', 'refs': []}]
            db = _make_db(events)
            self.addCleanup(db.close)
            engine = _FakeEngine(tmp)
            warnings = []

            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='flat'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=[]),
                mock.patch.object(projections, '_local_zone', return_value=timezone.utc),
                mock.patch.object(projections, '_present_receipt_names', return_value=None),
            ):
                plan = projections.receipt_view_plan(engine, db, warnings)

            self.assertEqual(plan, {'daily/2026-05-01.md': '', 'knowledge/outcomes.md': ''})
            self.assertEqual(warnings, [])

    def test_plan_with_warnings_none_skips_disk_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            daily_dir = Path(tmp) / 'daily'
            daily_dir.mkdir()
            (daily_dir / '2026-06-01.md').write_text('# Human\n', encoding='utf-8')
            events = [
                {'event_id': 'e1', 'created_at': '2026-06-01T10:00:00Z', 'summary': 's1', 'refs': []},
                {'event_id': 'e2', 'created_at': '2026-06-02T10:00:00Z', 'summary': 's2', 'refs': []},
            ]
            db = _make_db(events)
            self.addCleanup(db.close)
            engine = _FakeEngine(tmp)

            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='flat'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=[]),
                mock.patch.object(projections, '_local_zone', return_value=timezone.utc),
                mock.patch.object(
                    projections,
                    '_present_receipt_names',
                    side_effect=AssertionError('should not list receipts when warnings is None'),
                ),
            ):
                plan = projections.receipt_view_plan(engine, db)

            self.assertEqual(plan, {'daily/2026-06-02.md': '', 'knowledge/outcomes.md': ''})

    def test_plan_receipt_sources_filter_skips_missing_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = [
                {'event_id': 'keep', 'created_at': '2026-07-01T10:00:00Z', 'summary': 's1', 'refs': []},
                {'event_id': 'skip', 'created_at': '2026-07-02T10:00:00Z', 'summary': 's2', 'refs': []},
            ]
            db = _make_db(events)
            self.addCleanup(db.close)
            engine = _FakeEngine(tmp)
            warnings = []
            source_keep = 'receipts/' + _hash_value('keep') + '.md'

            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='flat'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=[]),
                mock.patch.object(projections, '_local_zone', return_value=timezone.utc),
                mock.patch.object(
                    projections,
                    '_present_receipt_names',
                    side_effect=AssertionError('should not list receipts when receipt_sources is set'),
                ),
            ):
                plan = projections._receipt_view_contents(
                    engine, db, warnings, receipt_sources={source_keep}, plan_only=True
                )

            self.assertEqual(plan, {'daily/2026-07-01.md': '', 'knowledge/outcomes.md': ''})
            self.assertEqual(warnings, [])

    def test_plan_only_undated_and_invalid_dates_omits_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = [
                {'event_id': 'u1', 'summary': 'no date', 'refs': []},
                {'event_id': 'b1', 'created_at': '2026-99-99', 'summary': 'invalid', 'refs': []},
            ]
            db = _make_db(events)
            self.addCleanup(db.close)
            engine = _FakeEngine(tmp)
            warnings = []

            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='flat'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=[]),
                mock.patch.object(projections, '_local_zone', return_value=timezone.utc),
            ):
                plan = projections.receipt_view_plan(engine, db, warnings)

            self.assertEqual(plan, {})
            self.assertEqual(
                warnings,
                [{
                    'source': 'receipts/' + _hash_value('b1') + '.md',
                    'reason': 'unreadable receipt created_at; omitted from daily/',
                }],
            )

    def test_plan_timezone_day_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = [
                {'event_id': 'tz1', 'created_at': '2026-01-01T23:30:00+00:00', 'summary': 'late utc', 'refs': []},
            ]
            _write_receipt_file(tmp, 'tz1')
            db = _make_db(events)
            self.addCleanup(db.close)
            engine = _FakeEngine(tmp)
            warnings = []

            with (
                mock.patch('vesper.preferences.read_daily_layout', return_value='flat'),
                mock.patch.object(projections, 'receipt_view_rows', return_value=[]),
                mock.patch.object(projections, '_local_zone', return_value=timezone(timedelta(hours=2))),
            ):
                plan = projections.receipt_view_plan(engine, db, warnings)

            self.assertEqual(plan, {'daily/2026-01-02.md': '', 'knowledge/outcomes.md': ''})
            self.assertEqual(warnings, [])


if __name__ == '__main__':
    unittest.main()
