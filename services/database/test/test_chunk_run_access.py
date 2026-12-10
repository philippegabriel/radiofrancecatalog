"""Test database-backed chunking and manual restart against a disposable database."""

from contextlib import closing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg2

from jobs.chunking.test.fixtures import tokenizer_cache
from psycopg2.extensions import connection as Connection

from chunking.database_job import chunk_episodes
from radiofrance.libs.radiofrance.episodes import CatalogueRow
from radiofrance.libs.database.insert_chunks import ChunkRecord, insert_chunk_set
from radiofrance.libs.database.insert_episodes import insert_episode
from radiofrance.libs.database.insert_transcripts import insert_transcript
from radiofrance.libs.database.runs import create_or_get_run
from radiofrance.libs.database.run_metrics import show_metrics
from radiofrance.libs.radiofrance.shows import ShowSelection


@unittest.skipUnless('RF_TEST_DATABASE_DSN' in os.environ, 'use bash services/database/test/test-pipeline')
class ChunkRunTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cache = tokenizer_cache(Path(temporary.name))
        environment = patch.dict(os.environ, {'HF_HUB_CACHE': str(cache)})
        environment.start()
        self.addCleanup(environment.stop)
        self.dsn = os.environ['RF_TEST_DATABASE_DSN']
        self.shows = ['test-' + uuid4().hex for _ in range(2)]
        selection: ShowSelection = {'shows': [], 'all_enabled': False, 'new_show_url': [
            f'https://www.radiofrance.fr/franceculture/podcasts/{show}' for show in self.shows]}
        self.runs = [create_or_get_run(self.dsn, 'test-' + str(uuid4()), selection, None, None)['id'] for _ in range(2)]
        self.episodes: list[int] = []
        with closing(psycopg2.connect(self.dsn)) as connection:
            for show in (self.shows[0], self.shows[0], self.shows[1]):
                row: CatalogueRow = {'id': f'{uuid4()}_5', 'show': show, 'published_ts': 100,
                    'published_iso': '', 'title': 'title', 'description': '', 'web_url': '',
                    'podcast_title': '', 'podcast_url': '', 'player_url': ''}
                episode_id = insert_episode(connection, self.runs[0], show, row)
                insert_episode(connection, self.runs[1], show, row)
                insert_transcript(connection, self.runs[0], show, episode_id,
                    [{'start': 0, 'end': 1, 'text': 'A' * 600}, {'start': 1, 'end': 2, 'text': 'B' * 600}])
                self.episodes.append(episode_id)

    def tearDown(self) -> None:
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('DELETE FROM semantic_chunk WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM chunk_set WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM transcript_segment WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM transcript WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM run_episodes WHERE run_id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM episodes WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM episode_identity WHERE id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM run_shows WHERE run_id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM runs WHERE id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM shows WHERE slug=ANY(%s)', (self.shows,))

    def test_interruption_restart_and_show_isolation(self) -> None:
        """A restart reuses complete sets without processing the other selected show."""
        calls = 0
        def interrupt(connection: Connection, run_id: int, episode_id: int, strategy_id: int,
                      chunks: list[ChunkRecord]) -> bool:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError('interrupted')
            return insert_chunk_set(connection, run_id, episode_id, strategy_id, chunks)
        with patch('chunking.database_job.insert_chunk_set', side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                chunk_episodes(self.runs[0], self.shows[0], self.dsn, page_size=1)
        self.assertEqual(chunk_episodes(self.runs[1], self.shows[0], self.dsn, page_size=1), 1)
        self.assertEqual(chunk_episodes(self.runs[1], self.shows[0], self.dsn), 0)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT episode_id, chunk_count, created_run_id FROM chunk_set WHERE episode_id=ANY(%s) ORDER BY episode_id', (self.episodes,))
            self.assertEqual(cursor.fetchall(), [(self.episodes[0], 1, self.runs[0]), (self.episodes[1], 1, self.runs[1])])
            cursor.execute('SELECT start_seq,end_seq,start_time,end_time FROM semantic_chunk WHERE episode_id=%s', (self.episodes[0],))
            self.assertEqual(cursor.fetchone(), (0, 1, 0.0, 2.0))

    def test_inconsistent_segment_count_is_not_committed(self) -> None:
        """Missing transcript segments cause failure before publishing a chunk set."""
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('DELETE FROM transcript_segment WHERE episode_id=%s AND seq=1', (self.episodes[0],))
        with self.assertRaisesRegex(ValueError, 'inconsistent'):
            chunk_episodes(self.runs[0], self.shows[0], self.dsn)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM chunk_set WHERE episode_id=ANY(%s)', (self.episodes,))
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_oversized_segment_does_not_commit_partial_episode(self) -> None:
        """An overlength segment leaves no completion row or earlier chunks for its episode."""
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('UPDATE transcript_segment SET text=%s WHERE episode_id=%s AND seq=1',
                           ('word ' * 385, self.episodes[0]))
        with self.assertRaisesRegex(ValueError, f'Episode {self.episodes[0]}, segment 1: .*limit 384'):
            chunk_episodes(self.runs[0], self.shows[0], self.dsn)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT (SELECT count(*) FROM chunk_set WHERE episode_id=%s), '
                           '(SELECT count(*) FROM semantic_chunk WHERE episode_id=%s)',
                           (self.episodes[0], self.episodes[0]))
            self.assertEqual(cursor.fetchone(), (0, 0))

    def test_unselected_show_is_rejected(self) -> None:
        """Do not process a show that is not selected for the database run."""
        with self.assertRaisesRegex(ValueError, 'not selected'):
            chunk_episodes(self.runs[0], 'affaires-sensibles', self.dsn)

    def test_progress_estimate_becomes_exact_after_chunking(self) -> None:
        """Estimate per-transcript character totals, then report exact chunk counts."""
        before = show_metrics(self.dsn, self.runs[0], self.shows[0])
        self.assertEqual(before['transcripts_checked'], 2)
        self.assertEqual(before['transcripts_generated'], 2)
        self.assertEqual(before['chunks_estimate'], 4)
        self.assertEqual(before['unchunked_transcripts'], 2)
        chunk_episodes(self.runs[0], self.shows[0], self.dsn)
        after = show_metrics(self.dsn, self.runs[0], self.shows[0])
        self.assertEqual(after['chunks_estimate'], 2)
        self.assertEqual(after['chunks_generated'], 2)
        self.assertEqual(after['unchunked_transcripts'], 0)


if __name__ == '__main__':
    unittest.main()
