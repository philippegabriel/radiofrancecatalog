"""Test description embedding compatibility and restart on a disposable database."""

import asyncio
from contextlib import closing
import json
import os
import unittest
from uuid import uuid4
from unittest.mock import AsyncMock, patch

import psycopg2

from embedding.description_database_job import embed_descriptions, model_identity
from radiofrance.libs.radiofrance.episodes import CatalogueRow
from radiofrance.libs.database.insert_description_embeddings import PendingDescription, insert_description_embedding, register_description_model
from radiofrance.libs.database.insert_episodes import insert_episode
from radiofrance.libs.database.runs import create_or_get_run
from radiofrance.libs.radiofrance.shows import ShowSelection
from radiofrance.libs.database.run_metrics import show_metrics


class FakeEncoder:
    """Return deterministic vectors and optionally fail on an invocation."""
    def __init__(self, fail_on: int = 0) -> None:
        self.calls = 0
        self.fail_on = fail_on
        self.documents: list[str] = []

    async def encode_formatted(self, formatted: list[str]) -> list[list[float]]:
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError('interrupted')
        self.documents.extend(formatted)
        return [[1.0] + [0.0] * 255 for _ in formatted]


@unittest.skipUnless('RF_TEST_DATABASE_DSN' in os.environ, 'use bash services/database/test/test-pipeline')
class DescriptionRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dsn = os.environ['RF_TEST_DATABASE_DSN']
        self.shows = ['test-' + uuid4().hex for _ in range(2)]
        selection: ShowSelection = {'shows': [], 'all_enabled': False, 'new_show_url': [
            f'https://www.radiofrance.fr/franceculture/podcasts/{show}' for show in self.shows]}
        self.runs = [create_or_get_run(self.dsn, 'test-' + str(uuid4()), selection, None, None)['id'] for _ in range(2)]
        self.episodes: list[int] = []
        with closing(psycopg2.connect(self.dsn)) as connection:
            for show, description in [(self.shows[0], 'description one'), (self.shows[0], 'description two'),
                                      (self.shows[0], 'description three'), (self.shows[0], '   '),
                                      (self.shows[1], 'other show')]:
                row: CatalogueRow = {'id': f'{uuid4()}_5', 'show': show, 'published_ts': 100,
                    'published_iso': '', 'title': 'title', 'description': description, 'web_url': '',
                    'podcast_title': '', 'podcast_url': '', 'player_url': ''}
                episode_id = insert_episode(connection, self.runs[0], show, row)
                insert_episode(connection, self.runs[1], show, row)
                self.episodes.append(episode_id)
            legacy = {**model_identity(), 'runtime': 'sentence-transformers', 'batch_size': 20, 'threads': 8}
            with connection, connection.cursor() as cursor:
                cursor.execute('INSERT INTO embedding_model(configuration) VALUES (%s::jsonb) RETURNING id', (json.dumps(legacy),))
                self.legacy: int = cursor.fetchone()[0]
                cursor.execute('INSERT INTO episode_embedding(episode_id,model_id,source_title,source_description,embedding,created_run_id) VALUES (%s,%s,%s,%s,%s::vector,%s)',
                    (self.episodes[0], self.legacy, 'title', 'description one', json.dumps([1.0] + [0.0] * 255), self.runs[0]))

    def tearDown(self) -> None:
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('DELETE FROM episode_embedding WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM run_episodes WHERE run_id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM episodes WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM episode_identity WHERE id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM run_shows WHERE run_id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM runs WHERE id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM embedding_model WHERE id=%s', (self.legacy,))
            cursor.execute('DELETE FROM shows WHERE slug=ANY(%s)', (self.shows,))

    def test_legacy_reuse_restart_and_show_isolation(self) -> None:
        """Keep matching legacy vectors and restart only missing work for this show."""
        encoder = FakeEncoder(fail_on=2)
        with patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': '/not-read-for-existing-runs'}), \
             self.assertRaisesRegex(RuntimeError, 'interrupted'):
            asyncio.run(embed_descriptions(self.runs[0], self.shows[0], self.dsn,
                                            encoder=encoder, page_size=1))
        retry = FakeEncoder()
        self.assertEqual(asyncio.run(embed_descriptions(self.runs[1], self.shows[0], self.dsn, encoder=retry)), 1)
        self.assertEqual(retry.documents, ['title: title | text: description three'])
        metrics = show_metrics(self.dsn, self.runs[1], self.shows[0])
        self.assertEqual(metrics['episodes'], 4)
        self.assertEqual(metrics['description_embeddings'], 3)
        self.assertEqual(metrics['descriptions_generated'], 1)
        self.assertEqual(metrics['descriptions_eligible'], 3)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT episode_id,model_id,created_run_id FROM episode_embedding WHERE episode_id=ANY(%s) ORDER BY episode_id', (self.episodes,))
            rows = cursor.fetchall()
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0][1], self.legacy)
            self.assertEqual([row[2] for row in rows], [self.runs[0], self.runs[0], self.runs[1]])

    def test_client_is_lazy_and_uses_frozen_identity(self) -> None:
        """Use one validated connection across pages and skip it for a cached restart."""
        from radiofrance.libs.database.insert_transcript_embeddings import read_run_model
        with closing(psycopg2.connect(self.dsn)) as connection:
            _, _, frozen = read_run_model(connection, self.runs[0], self.shows[0])
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.encode_formatted.side_effect = FakeEncoder().encode_formatted
        with patch('embedding.description_database_job.TritonEmbeddingClient', return_value=client) as factory, \
             patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': '/must-not-be-read'}):
            self.assertEqual(asyncio.run(embed_descriptions(self.runs[0], self.shows[0], self.dsn,
                                                            page_size=1)), 2)
            factory.assert_called_once()
            self.assertEqual(factory.call_args.args[0], frozen)
            self.assertEqual(client.encode_formatted.await_count, 2)
            client.__aexit__.assert_awaited_once()
            factory.reset_mock()
            self.assertEqual(asyncio.run(embed_descriptions(self.runs[1], self.shows[0], self.dsn)), 0)
            factory.assert_not_called()

    def test_server_failure_closes_connection_without_publishing_page(self) -> None:
        """Fail without retries or incomplete commits when Triton rejects inference."""
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.encode_formatted.side_effect = RuntimeError('server disappeared')
        with patch('embedding.description_database_job.TritonEmbeddingClient', return_value=client), \
             self.assertRaisesRegex(RuntimeError, 'server disappeared'):
            asyncio.run(embed_descriptions(self.runs[0], self.shows[0], self.dsn))
        client.encode_formatted.assert_awaited_once()
        client.__aexit__.assert_awaited_once()
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM episode_embedding WHERE episode_id=ANY(%s)', (self.episodes,))
            self.assertEqual(cursor.fetchone()[0], 1)  # Only the pre-existing vector.

    def test_changed_text_during_encoding_is_not_published(self) -> None:
        """A stale snapshot is rejected before writing its vector."""
        item: PendingDescription = {'episode_id': self.episodes[1], 'title': 'old', 'description': 'description two'}
        with closing(psycopg2.connect(self.dsn)) as connection:
            model = register_description_model(connection, model_identity())
            with self.assertRaisesRegex(ValueError, 'description changed'):
                insert_description_embedding(connection, self.runs[0], self.shows[0], item,
                                             model, model_identity(), [1.0] + [0.0] * 255)
            with connection.cursor() as cursor:
                cursor.execute('SELECT count(*) FROM episode_embedding WHERE episode_id=%s', (self.episodes[1],))
                self.assertEqual(cursor.fetchone()[0], 0)

    def test_metrics_identify_unknown_model(self) -> None:
        """Distinguish unknown compatibility from genuinely missing embeddings."""
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('UPDATE runs SET model_id=NULL WHERE id=%s', (self.runs[1],))
        metrics = show_metrics(self.dsn, self.runs[1], self.shows[0])
        self.assertFalse(metrics['model_known'])
        self.assertEqual(metrics['descriptions_eligible'], 3)
        self.assertTrue(show_metrics(self.dsn, self.runs[0], self.shows[0])['model_known'])

    def test_changed_source_updates_legacy_vector(self) -> None:
        """A changed description replaces the compatible legacy row in place."""
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute("UPDATE episodes SET description='revised' WHERE episode_id=%s", (self.episodes[0],))
        encoder = FakeEncoder()
        asyncio.run(embed_descriptions(self.runs[1], self.shows[0], self.dsn, encoder=encoder))
        self.assertIn('title: title | text: revised', encoder.documents)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT model_id,source_description,created_run_id FROM episode_embedding WHERE episode_id=%s', (self.episodes[0],))
            self.assertEqual(cursor.fetchall(), [(self.legacy, 'revised', self.runs[1])])


if __name__ == '__main__':
    unittest.main()
