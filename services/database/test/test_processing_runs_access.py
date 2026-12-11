"""Test frozen run creation and retries against a disposable database."""

from contextlib import closing
import os
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch
from radiofrance.libs.radiofrance.embedding_config import load_embedding_config

import psycopg2

from radiofrance.libs.database.runs import create_or_get_run
from radiofrance.libs.radiofrance.shows import ShowSelection


@unittest.skipUnless('RF_TEST_DATABASE_DSN' in os.environ, 'use bash services/database/test/test-pipeline')
class ProcessingRunAccessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dsn = os.environ['RF_TEST_DATABASE_DSN']
        self.airflow_id = 'test-' + str(uuid4())

    def tearDown(self) -> None:
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('DELETE FROM run_shows WHERE run_id IN (SELECT id FROM runs WHERE airflow_run_id = %s)', (self.airflow_id,))
            cursor.execute('DELETE FROM runs WHERE airflow_run_id = %s', (self.airflow_id,))

    def test_retry_reuses_frozen_selection_and_rejects_date_change(self) -> None:
        selection: ShowSelection = {'shows': ['affaires-sensibles'], 'all_enabled': False, 'new_show_url': []}
        first = create_or_get_run(self.dsn, self.airflow_id, selection, '2020-01-01', '2020-12-31')
        changed: ShowSelection = {'shows': ['les-pieds-sur-terre'], 'all_enabled': False, 'new_show_url': []}
        retry = create_or_get_run(self.dsn, self.airflow_id, changed, '2020-01-01', '2020-12-31')
        self.assertEqual(first, retry)
        self.assertEqual([show['slug'] for show in retry['shows']], ['affaires-sensibles'])
        with self.assertRaises(ValueError):
            create_or_get_run(self.dsn, self.airflow_id, selection, '2019-01-01', '2020-12-31')
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT r.strategy_id, r.model_id, count(rs.show_id) FROM runs r '
                           'JOIN run_shows rs ON rs.run_id=r.id WHERE r.id=%s GROUP BY r.id', (first['id'],))
            strategy, model, count = cursor.fetchone()
            self.assertIsNotNone(strategy)
            self.assertIsNotNone(model)
            self.assertEqual(count, 1)
            cursor.execute('SELECT configuration FROM chunk_strategy WHERE id=%s', (strategy,))
            configuration = cursor.fetchone()[0]
            self.assertEqual(configuration['name'], 'segment-tokens')
            self.assertEqual(configuration['max_tokens'], 512)
            self.assertEqual(configuration['version'], 2)
            self.assertNotIn('target_size', configuration)
            self.assertEqual(configuration['oversized_segment'], 'truncate-word-boundary')
            self.assertTrue(configuration['special_tokens'])
            self.assertEqual(configuration['tokenizer_revision'], load_embedding_config()['revision'])

    def test_registration_rolls_back_on_invalid_selection(self) -> None:
        slug = 'test-' + uuid4().hex
        selection: ShowSelection = {'shows': ['missing-show'], 'all_enabled': False,
            'new_show_url': [f'https://www.radiofrance.fr/franceculture/podcasts/{slug}']}
        with self.assertRaises(ValueError):
            create_or_get_run(self.dsn, self.airflow_id, selection, None, None)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT EXISTS (SELECT 1 FROM shows WHERE slug=%s), '
                           'EXISTS (SELECT 1 FROM runs WHERE airflow_run_id=%s)', (slug, self.airflow_id))
            self.assertEqual(cursor.fetchone(), (False, False))

    def test_retry_keeps_frozen_model_after_configuration_change(self) -> None:
        """Register the selected model at creation and never reread it on retry."""
        with patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': ''}):
            identity = load_embedding_config()
        identity['max_tokens'] = 4096
        selection: ShowSelection = {'shows': ['affaires-sensibles'], 'all_enabled': False, 'new_show_url': []}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'model.json'
            path.write_text(json.dumps(identity))
            with patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': str(path)}):
                first = create_or_get_run(self.dsn, self.airflow_id, selection, None, None)
                path.unlink()
                with patch.dict(os.environ, {'RF_CHUNK_MAX_TOKENS': 'invalid'}):
                    retry = create_or_get_run(self.dsn, self.airflow_id, selection, None, None)
        self.assertEqual(first, retry)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT m.configuration FROM runs r JOIN embedding_model m ON m.id=r.model_id WHERE r.id=%s', (first['id'],))
            self.assertEqual(cursor.fetchone()[0], identity)
