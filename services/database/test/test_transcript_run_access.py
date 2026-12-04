"""Test transcript checks, atomicity and restart against a disposable database."""

from contextlib import closing
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg2

from download.transcripts import download_transcripts
from radiofrance.libs.radiofrance.episodes import CatalogueRow
from radiofrance.libs.database.insert_episodes import insert_episode
from radiofrance.libs.database.insert_transcripts import insert_transcript
from radiofrance.libs.database.runs import create_or_get_run
from radiofrance.libs.radiofrance.shows import ShowSelection
from radiofrance.libs.radiofrance.types import TranscriptSegment


@unittest.skipUnless('RF_TEST_DATABASE_DSN' in os.environ, 'use bash services/database/test/test-pipeline')
class TranscriptRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dsn = os.environ['RF_TEST_DATABASE_DSN']
        self.slug = 'test-' + uuid4().hex
        selection: ShowSelection = {'shows': [], 'all_enabled': False,
            'new_show_url': [f'https://www.radiofrance.fr/franceculture/podcasts/{self.slug}']}
        self.runs = [create_or_get_run(self.dsn, 'test-' + str(uuid4()), selection, None, None)['id'] for _ in range(2)]
        self.episodes: list[int] = []
        with closing(psycopg2.connect(self.dsn)) as connection:
            for _ in range(3):
                row: CatalogueRow = {'id': f'{uuid4()}_5', 'show': self.slug, 'published_ts': 100,
                    'published_iso': '', 'title': 'title', 'description': '', 'web_url': '',
                    'podcast_title': '', 'podcast_url': '', 'player_url': ''}
                identity = insert_episode(connection, self.runs[0], self.slug, row)
                insert_episode(connection, self.runs[1], self.slug, row)
                self.episodes.append(identity)

    def tearDown(self) -> None:
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('DELETE FROM transcript_segment WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM transcript WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM run_episodes WHERE run_id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM episodes WHERE episode_id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM episode_identity WHERE id=ANY(%s)', (self.episodes,))
            cursor.execute('DELETE FROM run_shows WHERE run_id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM runs WHERE id=ANY(%s)', (self.runs,))
            cursor.execute('DELETE FROM shows WHERE slug=%s', (self.slug,))

    def test_empty_failure_and_manual_restart(self) -> None:
        """Completed and empty checks persist; a failure remains pending in a new run."""
        segment: TranscriptSegment = {'start': 1.0, 'end': 2.0, 'text': 'first'}
        with patch('download.transcripts.fetch_transcript', side_effect=[{'transcript': [segment]}, None, RuntimeError('HTTP failure')]) as fetch:
            with self.assertRaisesRegex(RuntimeError, 'HTTP failure'):
                download_transcripts(self.runs[0], self.slug, self.dsn, delay=0, page_size=2)
            self.assertEqual(fetch.call_count, 3)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT episode_id,segment_count,checked_run_id FROM transcript WHERE episode_id=ANY(%s) ORDER BY episode_id', (self.episodes,))
            self.assertEqual(cursor.fetchall(), [(self.episodes[0], 1, self.runs[0]), (self.episodes[1], 0, self.runs[0])])
        with patch('download.transcripts.fetch_transcript', return_value={'transcript': []}) as fetch:
            self.assertEqual(download_transcripts(self.runs[1], self.slug, self.dsn, delay=0, page_size=1), 1)
            self.assertEqual(fetch.call_count, 1)
        with closing(psycopg2.connect(self.dsn)) as connection:
            self.assertFalse(insert_transcript(connection, self.runs[1], self.slug, self.episodes[0], []))
            self.assertFalse(insert_transcript(connection, self.runs[1], self.slug, self.episodes[1], [segment]))
            with connection.cursor() as cursor:
                cursor.execute('SELECT count(*) FROM transcript_segment WHERE episode_id=%s', (self.episodes[0],))
                self.assertEqual(cursor.fetchone()[0], 1)

    def test_bad_response_does_not_mark_checked(self) -> None:
        """Reject malformed responses without publishing a transcript row."""
        with patch('download.transcripts.fetch_transcript', return_value={'transcript': [{'text': 'bad'}]}):
            with self.assertRaises(ValueError):
                download_transcripts(self.runs[0], self.slug, self.dsn, delay=0)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM transcript WHERE episode_id=ANY(%s)', (self.episodes,))
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_segment_write_failure_rolls_back_check(self) -> None:
        """A database error after inserting one segment rolls the entire check back."""
        with closing(psycopg2.connect(self.dsn)) as connection:
            with self.assertRaises(psycopg2.Error):
                insert_transcript(connection, self.runs[0], self.slug, self.episodes[0], [
                    {'start': 0, 'end': 1, 'text': 'good'},
                    {'start': 1, 'end': 2, 'text': None},  # pyright: ignore[reportArgumentType]
                ])
            with connection.cursor() as cursor:
                cursor.execute('SELECT count(*) FROM transcript WHERE episode_id=%s', (self.episodes[0],))
                self.assertEqual(cursor.fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
