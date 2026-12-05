"""Test database-backed embedding identity, reuse and episode recovery."""

from contextlib import closing
import json
import os
from pathlib import Path
import unittest
from uuid import uuid4
from unittest.mock import patch

import psycopg2

from embedding.transcript_database_job import embed_episodes, model_identity
from radiofrance.libs.radiofrance.episodes import CatalogueRow
from radiofrance.libs.database.insert_chunks import insert_chunk_set
from radiofrance.libs.database.insert_episodes import insert_episode, select_existing_episodes
from radiofrance.libs.database.insert_transcript_embeddings import insert_embedding_set, register_run_model
from radiofrance.libs.database.insert_transcripts import insert_transcript
from radiofrance.libs.database.runs import create_or_get_run
from radiofrance.libs.radiofrance.shows import ShowSelection


class FakeEncoder:
    """Deterministic unit vectors, optionally failing on a selected call."""
    def __init__(self, fail_on: int = 0) -> None:
        self.calls = 0
        self.fail_on = fail_on

    def encode(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError('interrupted')
        return [[1.0] + [0.0] * 255 for _ in texts]


@unittest.skipUnless('RF_TEST_DATABASE_DSN' in os.environ, 'use bash services/database/test/test-pipeline')
class EmbeddingRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dsn = os.environ['RF_TEST_DATABASE_DSN']
        self.slug = 'test-' + uuid4().hex
        selection: ShowSelection = {'shows': [], 'all_enabled': False,
            'new_show_url': [f'https://www.radiofrance.fr/franceculture/podcasts/{self.slug}']}
        self.runs = [create_or_get_run(self.dsn, 'test-' + str(uuid4()), selection, None, None)['id'] for _ in range(2)]
        self.episodes: list[int] = []
        with closing(psycopg2.connect(self.dsn)) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SELECT strategy_id FROM runs WHERE id=%s', (self.runs[0],))
                self.strategy: int = cursor.fetchone()[0]
            connection.rollback()
            for _ in range(3):
                row: CatalogueRow = {'id': f'{uuid4()}_5', 'show': self.slug, 'published_ts': 100,
                    'published_iso': '', 'title': 'title', 'description': '', 'web_url': '',
                    'podcast_title': '', 'podcast_url': '', 'player_url': ''}
                episode_id = insert_episode(connection, self.runs[0], self.slug, row)
                insert_episode(connection, self.runs[1], self.slug, row)
                insert_transcript(connection, self.runs[0], self.slug, episode_id,
                    [{'start': 0, 'end': 1, 'text': '  hello  '}, {'start': 1, 'end': 2, 'text': 'world'}])
                insert_chunk_set(connection, self.runs[0], episode_id, self.strategy,
                    [{'start_seq': 0, 'end_seq': 1, 'start_time': 0, 'end_time': 2}])
                self.episodes.append(episode_id)
            legacy = {**model_identity(), 'runtime': 'sentence-transformers', 'threads': 17,
                      'batch_size': 32, 'packages': {'torch': 'legacy-test'}}
            with connection, connection.cursor() as cursor:
                cursor.execute('INSERT INTO embedding_model(configuration) VALUES (%s::jsonb) RETURNING id', (json.dumps(legacy),))
                self.legacy: int = cursor.fetchone()[0]
                cursor.execute('INSERT INTO embedding_set VALUES (%s,%s,%s,1,%s)',
                               (self.episodes[0], self.strategy, self.legacy, self.runs[0]))
                cursor.execute('INSERT INTO chunk_embedding VALUES (%s,%s,%s,0,%s::vector)',
                               (self.episodes[0], self.strategy, self.legacy, json.dumps([1.0] + [0.0] * 255)))

    def tearDown(self) -> None:
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('DELETE FROM chunk_embedding WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM embedding_set WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM semantic_chunk WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM chunk_set WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM transcript_segment WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM transcript WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM run_episodes WHERE run_id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM episodes WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM episode_identity WHERE id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM run_shows WHERE run_id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM runs WHERE id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM embedding_model WHERE id=%s', (self.legacy,))
            cursor.execute('DELETE FROM shows WHERE slug=%s', (self.slug,))

    def test_legacy_identity_and_interrupted_restart(self) -> None:
        """Reuse runtime-varying legacy vectors, and retry only incomplete episodes."""
        encoder = FakeEncoder(fail_on=2)
        with patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': '/not-read-for-existing-runs'}), \
             self.assertRaisesRegex(RuntimeError, 'interrupted'):
            embed_episodes(self.runs[0], self.slug, Path('/unused'), self.dsn, encoder=encoder, page_size=1)
        retry = FakeEncoder()
        self.assertEqual(embed_episodes(self.runs[1], self.slug, Path('/unused'), self.dsn,
                                        encoder=retry, threads=8, batch_size=4), 1)
        self.assertEqual(retry.calls, 1)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT episode_id,model_id,created_run_id FROM embedding_set WHERE episode_id=ANY(%s) ORDER BY episode_id', (self.episodes,))
            rows = cursor.fetchall()
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0][1], self.legacy)
            self.assertEqual([row[2] for row in rows], [self.runs[0], self.runs[0], self.runs[1]])
            cursor.execute('SELECT configuration FROM embedding_model WHERE id=%s', (rows[1][1],))
            self.assertEqual(cursor.fetchone()[0], model_identity())
        next_run = create_or_get_run(self.dsn, 'test-' + str(uuid4()),
            {'shows': [self.slug], 'all_enabled': False, 'new_show_url': []}, None, None)['id']
        self.runs.append(next_run)
        with closing(psycopg2.connect(self.dsn)) as connection:
            self.assertEqual(select_existing_episodes(connection, next_run, self.slug), 0)

    def test_wrong_count_rolls_back_set(self) -> None:
        """A vector count mismatch rolls back the already inserted set row."""
        with closing(psycopg2.connect(self.dsn)) as connection:
            model, strategy = register_run_model(connection, self.runs[0], model_identity())
            with self.assertRaisesRegex(ValueError, 'count does not match'):
                insert_embedding_set(connection, self.runs[0], self.slug, self.episodes[1],
                                     strategy, model, model_identity(), [])
            with connection.cursor() as cursor:
                cursor.execute('SELECT count(*) FROM embedding_set WHERE episode_id=%s', (self.episodes[1],))
                self.assertEqual(cursor.fetchone()[0], 0)

    def test_invalid_vector_does_not_publish_set(self) -> None:
        """Invalid vectors fail before a completion record can be inserted."""
        class InvalidEncoder:
            def encode(self, texts: list[str]) -> list[list[float]]:
                return [[0.0] * 256 for _ in texts]
        with self.assertRaisesRegex(ValueError, 'Invalid normalized'):
            embed_episodes(self.runs[0], self.slug, Path('/unused'), self.dsn, encoder=InvalidEncoder())
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM embedding_set WHERE episode_id=ANY(%s)', (self.episodes,))
            self.assertEqual(cursor.fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
