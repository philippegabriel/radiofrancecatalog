"""Verify the database-backed pipeline and its integration assertions."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import psycopg2

from jobs.chunking.test.fixtures import tokenizer_cache

from radiofrance.libs.radiofrance.types import Transcript


@unittest.skipUnless('RF_TEST_DATABASE_DSN' in os.environ, 'requires a disposable database')
class PipelineDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        """Clear only the explicitly configured disposable database."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cache = tokenizer_cache(Path(temporary.name))
        environment = patch.dict(os.environ, {'HF_HUB_CACHE': str(cache)})
        environment.start()
        self.addCleanup(environment.stop)
        self.dsn = os.environ['RF_TEST_DATABASE_DSN']
        with psycopg2.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute('TRUNCATE import_run, episode_identity, chunk_strategy, embedding_model RESTART IDENTITY CASCADE')

    def test_two_episode_integration_assertions(self) -> None:
        """Run both database-backed passes with fake inference and verify CI assertions."""
        from chunking.database_job import chunk_episodes
        from download.episode_selection import read_selection
        from download.episodes import download_episodes
        from download.transcripts import download_transcripts
        from embedding.transcript_database_job import embed_episodes
        from embedding.description_database_job import embed_descriptions
        from radiofrance.libs.database.runs import create_or_get_run
        from jobs.download.test.test_download_job import episode
        project = Path(__file__).resolve().parents[3]
        selection = read_selection(project / 'ci/fixtures/le-cours-de-l-histoire.json', 'le-cours-de-l-histoire')
        rows = []
        for item in selection['episodes']:
            item['segment_count'] = 1
            row = episode(item['episode_id'], item['published_ts'])
            row['show'] = selection['show']
            row['published_iso'] = item['published_iso']
            rows.append(row)
        class FakeDescriptionEncoder:
            async def encode_formatted(self, formatted: list[str]) -> list[list[float]]:
                return [[1.0] + [0.0] * 255 for _ in formatted]
        class FakeTranscriptEncoder:
            async def encode_formatted(self, texts: list[str], /) -> list[list[float]]:
                return [[1.0] + [0.0] * 255 for _ in texts]
        transcript: Transcript = {'transcript': [{'start': 0.0, 'end': 1.0, 'text': 'Texte français.'}]}
        with tempfile.TemporaryDirectory() as directory:
            chosen = Path(directory) / 'selection.json'
            chosen.write_text(json.dumps(selection))
            for airflow_id in ('integration-test-first', 'integration-test__restart'):
                run = create_or_get_run(self.dsn, airflow_id,
                    {'shows': [selection['show']], 'all_enabled': False, 'new_show_url': []}, None, None)['id']
                with patch('download.episodes.fetch_all', return_value=iter(rows)):
                    download_episodes(run, selection['show'], 'test', self.dsn, chosen)
                with patch('download.transcripts.fetch_transcript', return_value=transcript):
                    download_transcripts(run, selection['show'], self.dsn, delay=0)
                chunk_episodes(run, selection['show'], self.dsn)
                asyncio.run(embed_descriptions(run, selection['show'], self.dsn, encoder=FakeDescriptionEncoder()))
                asyncio.run(embed_episodes(run, selection['show'], self.dsn, encoder=FakeTranscriptEncoder()))
            psql = str(Path(os.environ['PG_BINDIR']) / 'psql') if 'PG_BINDIR' in os.environ else shutil.which('psql')
            assert psql is not None
            arguments = [psql, self.dsn, '-v', 'ON_ERROR_STOP=1', '-v', 'fixture=' + json.dumps(selection),
                         '-v', 'first_run=integration-test-first', '-v', 'restart_run=integration-test__restart']
            sql = (project / 'ci/verify-integration.sql').read_text()
            checked = subprocess.run(arguments, input=sql, text=True, capture_output=True)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            with psycopg2.connect(self.dsn) as connection, connection.cursor() as cursor:
                cursor.execute('DELETE FROM chunk_embedding WHERE episode_id=(SELECT min(episode_id) FROM chunk_embedding)')
            rejected = subprocess.run(arguments, input=sql, text=True, capture_output=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('episode without embeddings', rejected.stderr)
