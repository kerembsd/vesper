"""Parity between the optional index and full ranking, including stale caches."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from vesper import search_index
from vesper.core import MemoryStore
from vesper.sync import SyncEngine


class SearchIndexTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        notes = self.vault / 'notes'
        notes.mkdir(parents=True)
        for i in range(80):
            meta = dict(title=f'Kayıt {i}', project=f'grup{i%2}', id=f'doc{i}')
            if i == 12:
                meta.update(aliases=['Kuzey Kulesi'], workspace_readers=['grup1'])
            if i == 2:
                meta.update(visibility='private')
            body = 'Arşiv kaydı ' * (1 + i % 6)
            if i % 10 == 2:
                body += 'Pusulamercek kararları ' * (1 + i % 3)
            self.write(i, meta, body)
        self.engine = SyncEngine(self.vault, self.state)
        self.store = self.engine.store
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def write(self, index, metadata, text):
        (self.vault / f'notes/item-{index}.md').write_text(
            '---\n' + json.dumps(metadata) + '\n---\n' + text, encoding='utf-8')

    def query(self, query, **kw):
        return self.store.context_for('codex', query, explicit=True, limit=20, **kw)

    def test_equivalence_and_incremental_refresh(self):
        queries = ['pusulamercek', 'Kuzey Kulesi', 'arşiv', 'pusulamercek kararları',
                   'pusulamerck', 'item-12', 'kayıt', 'missing', 'kararlar']
        expected = [self.query(q) for q in queries]
        report = search_index.warm(self.store)
        self.assertEqual(report['updated'], 79)
        self.assertEqual(search_index.warm(self.store)['updated'], 0)
        with patch.object(self.store, '_name_match_score', wraps=self.store._name_match_score) as score:
            self.assertEqual(self.query(queries[0]), expected[0])
            self.assertLess(score.call_count, 20)
        for query, original in zip(queries, expected):
            with self.subTest(query=query):
                self.assertEqual(self.query(query), original)
        self.write(5, {'id': 'doc5'}, 'pusulamercek değişiklik')
        self.engine.sync()
        self.assertIn('doc5', {r['id'] for r in self.query(queries[0])['records']})
        self.assertEqual(search_index.warm(self.store)['updated'], 1)

    def test_withdrawal_and_read_only(self):
        search_index.warm(self.store)
        before = (self.state / 'token-counts.json').read_bytes()
        reader = MemoryStore(self.state, self.vault, read_only=True)
        reader.context_for('claude', 'pusulamercek', explicit=True)
        self.assertEqual((self.state / 'token-counts.json').read_bytes(), before)
        with self.assertRaises(ValueError):
            search_index.warm(reader)
        self.write(12, {'id': 'doc12', 'visibility': 'private'}, 'private')
        (self.vault / 'notes/item-22.md').unlink()
        self.engine.sync()
        with self.store._connect() as db:
            for table in ['search_docs', 'search_terms']:
                self.assertFalse(db.execute(f"SELECT 1 FROM {table} WHERE id IN ('doc2','doc12','doc22')").fetchone())
        self.assertFalse((self.state / 'token-counts.json').exists())

    def test_direct_visibility_change_invalidates_search(self):
        search_index.warm(self.store)
        row = next(row for row in self.store._records() if row['id'] == 'doc12')
        self.store.update_task('doc12', row['revision'], {'visibility': 'private'})
        with self.store._connect() as db:
            self.assertIsNone(db.execute("SELECT id FROM search_docs WHERE id='doc12'").fetchone())
            self.assertIsNone(db.execute("SELECT id FROM search_terms WHERE id='doc12'").fetchone())
        self.assertFalse((self.state / 'token-counts.json').exists())

    def test_concurrent_withdrawal_cancels_warmup(self):
        eligible = self.store._eligible

        def withdraw(*args, **kwargs):
            snapshot = eligible(*args, **kwargs)
            (self.vault / 'notes/item-12.md').unlink()
            self.engine.sync()
            return snapshot

        with patch.object(self.store, '_eligible', side_effect=withdraw):
            self.assertEqual(search_index.warm(self.store)['status'], 'pending')
        self.assertFalse((self.state / 'token-counts.json').exists())

    def test_project_grants_and_supersession(self):
        search_index.warm(self.store)
        rows = self.store._query_records('grup1')
        self.assertEqual(len(rows), 41)
        self.assertEqual([r['id'] for r in self.query('pusulamercek', project='grup1')['records']], ['doc12'])
        self.write(3, {'id': 'doc3', 'project': 'grup0', 'supersedes': ['doc12']}, 'new')
        self.engine.sync()
        self.assertEqual(len(self.store._query_records('grup1')), 80)
        self.assertFalse(self.query('pusulamercek', project='grup1')['records'])

    def test_opening_and_mixed_ingest(self):
        result = self.store.source_snapshot(['item-12.md'], source_directory='notes')
        self.assertEqual(result['records'][0]['id'], 'doc12')
        self.store.ingest({'source': 'notes/item-7.md', 'id': 'extra', 'text': 'lorem'})
        result = self.store.source_snapshot(['item-7.md'], source_directory='notes')
        self.assertEqual(len(result['records']), 1)
        self.assertEqual(len(self.store._query_records('grup1')), 81)
