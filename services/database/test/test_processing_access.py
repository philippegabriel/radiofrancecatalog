"""Exercise the shared processing access layer against the disposable database."""

import os
import unittest
from uuid import uuid4

import psycopg2

from radiofrance.libs.database import find_episodes_needing_chunks, insert_chunk_set
from radiofrance.libs.database.insert_chunks import ChunkRecord


@unittest.skipUnless('RF_TEST_DATABASE_DSN' in os.environ, 'use bash services/database/test/test-pipeline')
class ProcessingAccessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.connection = psycopg2.connect(os.environ['RF_TEST_DATABASE_DSN'])
        with self.connection, self.connection.cursor() as cursor:
            cursor.execute("INSERT INTO runs DEFAULT VALUES RETURNING id")
            self.run_id = cursor.fetchone()[0]
            cursor.execute('INSERT INTO chunk_strategy(configuration) VALUES (%s::jsonb) RETURNING id',
                           ('{"test": "' + str(uuid4()) + '"}',))
            self.strategy = cursor.fetchone()[0]
            cursor.execute('SELECT id,slug FROM shows LIMIT 1')
            show, self.show = cursor.fetchone()
            self.episodes: list[int] = []
            for selected in (True, True, False):
                cursor.execute('INSERT INTO episode_identity(source_uuid,source_suffix) VALUES (%s,0) RETURNING id',
                               (str(uuid4()),))
                episode = cursor.fetchone()[0]
                self.episodes.append(episode)
                cursor.execute('INSERT INTO episodes(episode_id,show_id,published_ts) VALUES (%s,%s,0)', (episode, show))
                cursor.execute('INSERT INTO transcript(episode_id,segment_count) VALUES (%s,1)', (episode,))
                cursor.execute("INSERT INTO transcript_segment VALUES (%s,0,0,1,NULL,'text')", (episode,))
                if selected:
                    cursor.execute('INSERT INTO run_episodes VALUES (%s,%s)', (self.run_id, episode))

    def tearDown(self) -> None:
        self.connection.rollback()
        with self.connection, self.connection.cursor() as cursor:
            cursor.execute('DELETE FROM semantic_chunk WHERE episode_id = ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM chunk_set WHERE episode_id = ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM run_episodes WHERE run_id = %s', (self.run_id,))
            cursor.execute('DELETE FROM transcript_segment WHERE episode_id = ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM transcript WHERE episode_id = ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM episodes WHERE episode_id = ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM episode_identity WHERE id = ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM chunk_strategy WHERE id = %s', (self.strategy,))
            cursor.execute('DELETE FROM runs WHERE id = %s', (self.run_id,))
        self.connection.close()

    def test_pagination_atomic_publication_and_retry(self) -> None:
        chunk: ChunkRecord = {'start_seq': 0, 'end_seq': 0, 'start_time': 0, 'end_time': 1}
        first, second, outside = self.episodes
        self.assertEqual(find_episodes_needing_chunks(self.connection, self.run_id, self.strategy, self.show, limit=1), [first])
        self.assertEqual(find_episodes_needing_chunks(self.connection, self.run_id, self.strategy, self.show,
                                                      after_episode_id=first, limit=1), [second])
        self.connection.rollback()
        with self.assertRaises(psycopg2.IntegrityError):
            insert_chunk_set(self.connection, self.run_id, first, self.strategy,
                           [chunk, {**chunk, 'end_seq': 99}])
        self.assertEqual(find_episodes_needing_chunks(self.connection, self.run_id, self.strategy, self.show), [first, second])
        self.connection.rollback()
        self.assertTrue(insert_chunk_set(self.connection, self.run_id, first, self.strategy, [chunk]))
        self.assertFalse(insert_chunk_set(self.connection, self.run_id, first, self.strategy, [chunk]))
        with self.assertRaises(ValueError):
            insert_chunk_set(self.connection, self.run_id, outside, self.strategy, [chunk])
        self.assertEqual(find_episodes_needing_chunks(self.connection, self.run_id, self.strategy, self.show), [second])
        with self.assertRaises(ValueError):
            insert_chunk_set(self.connection, self.run_id, second, self.strategy, [chunk])
        self.connection.rollback()
        with self.connection.cursor() as cursor:
            cursor.execute('SELECT chunk_count, created_run_id FROM chunk_set WHERE episode_id=%s', (first,))
            self.assertEqual(cursor.fetchone(), (1, self.run_id))


if __name__ == '__main__':
    unittest.main()
