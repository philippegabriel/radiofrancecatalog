"""Test database-backed download, interruption and manual restart."""

from contextlib import closing
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg2

from download.episodes import download_episodes
from radiofrance.libs.database.insert_episodes import insert_episode
from radiofrance.libs.database.runs import create_or_get_run
from radiofrance.libs.radiofrance.episodes import CatalogueRow
from radiofrance.libs.radiofrance.shows import ShowSelection
from radiofrance.libs.radiofrance.types import EpisodeRow


@unittest.skipUnless('RF_TEST_DATABASE_DSN' in os.environ, 'use bash services/database/test/test-pipeline')
class EpisodeRunAccessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dsn = os.environ['RF_TEST_DATABASE_DSN']
        self.slug = 'test-' + uuid4().hex
        self.url = f'https://www.radiofrance.fr/franceculture/podcasts/{self.slug}'
        selection: ShowSelection = {'shows': [], 'all_enabled': False, 'new_show_url': [self.url]}
        self.run1 = create_or_get_run(self.dsn, 'test-' + str(uuid4()), selection, None, None)['id']
        self.run2 = create_or_get_run(self.dsn, 'test-' + str(uuid4()), selection, None, None)['id']
        self.rows: list[EpisodeRow] = []
        for timestamp in (100, 200, 200, 300):
            self.rows.append({'id': f'{uuid4()}_5', 'show': self.slug, 'published_ts': timestamp,
                'published_iso': '', 'title': 'title', 'description': 'description', 'web_url': '',
                'podcast_title': '', 'podcast_url': '', 'player_url': ''})

    def tearDown(self) -> None:
        with closing(psycopg2.connect(self.dsn)) as connection, connection, connection.cursor() as cursor:
            cursor.execute('DELETE FROM run_episodes WHERE run_id IN (%s,%s)', (self.run1, self.run2))
            cursor.execute('DELETE FROM episodes WHERE show_id=(SELECT id FROM shows WHERE slug=%s) RETURNING episode_id', (self.slug,))
            ids = [row[0] for row in cursor.fetchall()]
            cursor.execute('DELETE FROM episode_identity WHERE id=ANY(%s)', (ids,))
            cursor.execute('DELETE FROM run_shows WHERE run_id IN (%s,%s)', (self.run1, self.run2))
            cursor.execute('DELETE FROM runs WHERE id IN (%s,%s)', (self.run1, self.run2))
            cursor.execute('DELETE FROM shows WHERE slug=%s', (self.slug,))

    def test_interruption_resumes_watermark_and_preserves_provenance(self) -> None:
        """Failure after one same-second episode cannot skip other episodes."""
        calls = 0
        def fail_after_two(connection: object, run_id: int, show: str, row: CatalogueRow) -> int:
            nonlocal calls
            calls += 1
            if calls == 3:
                raise RuntimeError('interrupted')
            return insert_episode(connection, run_id, show, row)  # pyright: ignore[reportArgumentType]

        def fetch(key: str, url: str, since_ts: int = 0, until_ts: int | None = None) -> list[EpisodeRow]:
            return [row for row in reversed(self.rows) if int(row['published_ts'] or 0) > since_ts]

        with patch('download.episodes.fetch_all', side_effect=fetch), patch('download.episodes.insert_episode', side_effect=fail_after_two):
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                download_episodes(self.run1, self.slug, 'key', self.dsn)
        with patch('download.episodes.fetch_all', side_effect=fetch):
            download_episodes(self.run2, self.slug, 'key', self.dsn)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT count(*), count(*) FILTER (WHERE created_run_id=%s) FROM episodes WHERE show_id=(SELECT id FROM shows WHERE slug=%s)', (self.run1, self.slug))
            self.assertEqual(cursor.fetchone(), (4, 2))
            cursor.execute('SELECT count(*) FROM run_episodes WHERE run_id=%s', (self.run2,))
            self.assertEqual(cursor.fetchone(), (4,))

    def test_rejects_unselected_show_and_does_not_write(self) -> None:
        """A job cannot add a show outside the run's selection."""
        with self.assertRaisesRegex(ValueError, 'not selected'):
            download_episodes(self.run1, 'affaires-sensibles', 'key', self.dsn)
        with closing(psycopg2.connect(self.dsn)) as connection, connection.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM run_episodes WHERE run_id=%s', (self.run1,))
            self.assertEqual(cursor.fetchone(), (0,))
