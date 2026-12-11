"""Test database-backed chunking and manual restart against a disposable database."""

from contextlib import closing
import os
import asyncio
from unittest.mock import AsyncMock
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
from radiofrance.libs.database.insert_transcript_embeddings import select_embedding_texts
from embedding.transcript_database_job import embed_episodes, model_identity
from chunking.strategy import token_chunk_strategy
from radiofrance.libs.embedding_model.tokenizer import document_token_counter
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
            cursor.execute('DELETE FROM shows WHERE slug=ANY(%s)', (self.shows,))

    def test_interruption_restart_and_show_isolation(self) -> None:
        """A restart reuses complete sets without processing the other selected show."""
        calls = 0
        def interrupt(connection: Connection, run_id: int, episode_id: int, strategy_id: int,
                      chunks: list[ChunkRecord], *, segment_token_counts: list[int] | None = None) -> bool:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError('interrupted')
            return insert_chunk_set(connection, run_id, episode_id, strategy_id, chunks,
                                    segment_token_counts=segment_token_counts)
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

    def test_segment_counts_cover_original_text_and_run_model(self) -> None:
        """Persist exact untruncated lengths, including blank segments, and reuse them."""
        original = 'word ' * 520
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('UPDATE transcript_segment SET text=%s WHERE episode_id=%s AND seq=0',
                           (original, self.episodes[0]))
            cursor.execute('UPDATE transcript_segment SET text=%s WHERE episode_id=%s AND seq=1',
                           ('   ', self.episodes[0]))
        self.assertEqual(chunk_episodes(self.runs[0], self.shows[0], self.dsn), 2)
        count = document_token_counter(token_chunk_strategy(model_identity()))
        self.assertGreater(count(original.strip()), 512)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT seq, token_count, model_id=(SELECT model_id FROM runs WHERE id=%s) '
                           'FROM transcript_segment_token_count WHERE episode_id=%s ORDER BY seq',
                           (self.runs[0], self.episodes[0]))
            self.assertEqual(cursor.fetchall(), [(0, count(original.strip()), True), (1, count(''), True)])
            cursor.execute('SELECT count(*) FROM transcript_segment_token_count WHERE episode_id=%s',
                           (self.episodes[2],))
            self.assertEqual(cursor.fetchone()[0], 0)
        self.assertEqual(chunk_episodes(self.runs[1], self.shows[0], self.dsn), 0)

    def test_segment_counts_roll_back_with_invalid_chunks(self) -> None:
        """A failed chunk insertion leaves neither counts nor a completion marker."""
        with closing(psycopg2.connect(self.dsn)) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SELECT strategy_id FROM runs WHERE id=%s', (self.runs[0],))
                strategy = cursor.fetchone()[0]
            connection.rollback()
            invalid: ChunkRecord = {'start_seq': 0, 'end_seq': 99, 'start_time': 0, 'end_time': 2}
            with self.assertRaises(psycopg2.IntegrityError):
                insert_chunk_set(connection, self.runs[0], self.episodes[0], strategy, [invalid],
                                 segment_token_counts=[10, 20])
            with self.assertRaisesRegex(ValueError, 'complete transcript'):
                insert_chunk_set(connection, self.runs[0], self.episodes[0], strategy, [],
                                 segment_token_counts=[10])
            with connection.cursor() as cursor:
                cursor.execute('SELECT count(*) FROM transcript_segment_token_count WHERE episode_id=%s',
                               (self.episodes[0],))
                self.assertEqual(cursor.fetchone()[0], 0)
                cursor.execute('SELECT count(*) FROM chunk_set WHERE episode_id=%s', (self.episodes[0],))
                self.assertEqual(cursor.fetchone()[0], 0)

    def test_inconsistent_segment_count_is_not_committed(self) -> None:
        """Missing transcript segments cause failure before publishing a chunk set."""
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('DELETE FROM transcript_segment WHERE episode_id=%s AND seq=1', (self.episodes[0],))
        with self.assertRaisesRegex(ValueError, 'inconsistent'):
            chunk_episodes(self.runs[0], self.shows[0], self.dsn)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM chunk_set WHERE episode_id=ANY(%s)', (self.episodes,))
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_oversized_singleton_is_truncated_without_changing_source_or_losing_neighbors(self) -> None:
        """Store original bounds; truncate only the request, warn, and retain neighboring text."""
        original = 'word ' * 520
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('UPDATE transcript_segment SET text=%s WHERE episode_id=%s AND seq=1',
                           (original, self.episodes[0]))
            cursor.execute('INSERT INTO transcript_segment VALUES (%s,2,2,3,NULL,%s)', (self.episodes[0], 'after'))
            cursor.execute('UPDATE transcript SET segment_count=3 WHERE episode_id=%s', (self.episodes[0],))
        self.assertEqual(chunk_episodes(self.runs[0], self.shows[0], self.dsn), 2)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT text FROM transcript_segment WHERE episode_id=%s AND seq=1', (self.episodes[0],))
            self.assertEqual(cursor.fetchone()[0], original)
            cursor.execute('SELECT strategy_id FROM runs WHERE id=%s', (self.runs[0],))
            strategy = cursor.fetchone()[0]
            texts = select_embedding_texts(connection, self.runs[0], self.shows[0], self.episodes[0], strategy)
            self.assertEqual(len(texts), 3)
            self.assertEqual(texts[0], 'A' * 600)
            self.assertEqual(texts[-1], 'after')
            self.assertEqual(texts[1], original.strip())
        encoder = AsyncMock()

        async def encode(documents: list[str]) -> list[list[float]]:
            return [[1.0] + [0.0] * 255 for _ in documents]

        encoder.encode_formatted.side_effect = encode
        with self.assertLogs('embedding.transcript_database_job', level='WARNING') as logs:
            self.assertEqual(asyncio.run(embed_episodes(self.runs[0], self.shows[0], self.dsn, encoder=encoder)), 2)
        self.assertIn('TRUNCATED_SEGMENT', '\n'.join(logs.output))
        encoded = encoder.encode_formatted.call_args_list[0].args[0]
        self.assertEqual(encoded[0], 'title: none | text: ' + texts[0])
        self.assertEqual(encoded[-1], 'title: none | text: ' + texts[-1])
        self.assertTrue(('title: none | text: ' + original.strip()).startswith(encoded[1]))
        count = document_token_counter(token_chunk_strategy(model_identity()))
        self.assertLessEqual(count(encoded[1].removeprefix('title: none | text: ')), 512)
        self.assertNotIn(original.strip(), encoded[1])
        self.assertEqual(chunk_episodes(self.runs[1], self.shows[0], self.dsn), 0)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT text FROM transcript_segment WHERE episode_id=%s AND seq=1', (self.episodes[0],))
            self.assertEqual(cursor.fetchone()[0], original)

    def test_new_strategy_processes_only_new_episode_and_counts_existing_work(self) -> None:
        """A changed limit leaves old chunks/vectors intact and processes only new work."""
        self.assertEqual(chunk_episodes(self.runs[0], self.shows[0], self.dsn), 2)
        encoder = AsyncMock()

        async def encode(documents: list[str]) -> list[list[float]]:
            return [[1.0] + [0.0] * 255 for _ in documents]

        encoder.encode_formatted.side_effect = encode
        self.assertEqual(asyncio.run(embed_episodes(self.runs[0], self.shows[0], self.dsn, encoder=encoder)), 2)
        with patch.dict(os.environ, {'RF_CHUNK_MAX_TOKENS': '256'}):
            next_run = create_or_get_run(self.dsn, 'test-' + str(uuid4()),
                {'shows': [self.shows[0]], 'all_enabled': False, 'new_show_url': []},
                '1970-01-01', '1970-01-01')['id']
        self.runs.append(next_run)
        from radiofrance.libs.database.insert_episodes import select_existing_episodes
        with closing(psycopg2.connect(self.dsn)) as connection:
            self.assertEqual(select_existing_episodes(connection, next_run, self.shows[0]), 2)
            row: CatalogueRow = {'id': f'{uuid4()}_5', 'show': self.shows[0], 'published_ts': 101,
                'published_iso': '', 'title': 'new', 'description': '', 'web_url': '',
                'podcast_title': '', 'podcast_url': '', 'player_url': ''}
            added = insert_episode(connection, next_run, self.shows[0], row)
            self.episodes.append(added)
            insert_transcript(connection, next_run, self.shows[0], added,
                [{'start': 0, 'end': 1, 'text': 'new text'}])
        self.assertEqual(chunk_episodes(next_run, self.shows[0], self.dsn), 1)
        metrics = show_metrics(self.dsn, next_run, self.shows[0])
        self.assertEqual((metrics['chunks'], metrics['chunks_generated'], metrics['embeddings']), (3, 1, 2))
        encoder.reset_mock()
        self.assertEqual(asyncio.run(embed_episodes(next_run, self.shows[0], self.dsn, encoder=encoder)), 1)
        encoder.encode_formatted.assert_awaited_once_with(['title: none | text: new text'])
        metrics = show_metrics(self.dsn, next_run, self.shows[0])
        self.assertEqual((metrics['embeddings'], metrics['generated']), (3, 1))

    def test_unselected_show_is_rejected(self) -> None:
        """Do not process a show that is not selected for the database run."""
        with self.assertRaisesRegex(ValueError, 'not selected'):
            chunk_episodes(self.runs[0], 'affaires-sensibles', self.dsn)

    def test_progress_estimate_becomes_exact_after_chunking(self) -> None:
        """Estimate per-transcript character totals, then report exact chunk counts."""
        before = show_metrics(self.dsn, self.runs[0], self.shows[0])
        self.assertEqual(before['transcripts_checked'], 2)
        self.assertEqual(before['transcripts_generated'], 2)
        self.assertEqual(before['chunks_estimate'], 2)
        self.assertEqual(before['unchunked_transcripts'], 2)
        chunk_episodes(self.runs[0], self.shows[0], self.dsn)
        after = show_metrics(self.dsn, self.runs[0], self.shows[0])
        self.assertEqual(after['chunks_estimate'], 2)
        self.assertEqual(after['chunks_generated'], 2)
        self.assertEqual(after['unchunked_transcripts'], 0)


if __name__ == '__main__':
    unittest.main()
