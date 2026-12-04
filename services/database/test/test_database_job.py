"""Real PostgreSQL loader checks against an explicitly supplied disposable database."""

import csv
import json
import os
import sys
import subprocess
import shutil
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import psycopg2

from chunking.job import run_chunking
import database_loader.job as job
from embedding.transcript_embedding import run_embedding, write_json
from jobs.embedding.test import test_transcript_embedding_job as fixtures
from radiofrance.libs.radiofrance.episodes import CatalogueRow
from radiofrance.libs.artifacts.storage import CHUNK_DIRECTORY
from radiofrance.libs.radiofrance.types import Transcript


@unittest.skipUnless('RF_TEST_DATABASE_DSN' in os.environ, 'requires an explicit disposable database; use bash services/database/test/test-loader')
class DatabaseJobTests(unittest.TestCase):
    def setUp(self) -> None:
        """Clear only this explicitly disposable, preinitialized test database."""
        self.dsn = os.environ['RF_TEST_DATABASE_DSN']
        connection = psycopg2.connect(self.dsn)
        try:
            with connection:
                with connection.cursor() as cursor:
                    cursor.execute('TRUNCATE import_run, episode_identity, chunk_strategy, embedding_model RESTART IDENTITY CASCADE')
        finally:
            connection.close()

    def fixture(self, root: Path, name: str = 'run', text: str = 'Texte français.', empty: bool = False) -> job.Prepared:
        """Build real download/chunk/embedding artifacts with deterministic test vectors."""
        downloads, chunks = root / 'downloads', root / 'chunks'
        download = downloads / name
        download.mkdir(parents=True)
        identity = '11111111-1111-4111-8111-111111111111_5'
        entry: CatalogueRow = {'show': 'mecaniques-du-journalisme', 'published_iso': '2026-10-01T12:00:00+00:00',
            'published_ts': 1790856000, 'title': text, 'description': 'description',
            'web_url': 'https://example.test/episode', 'podcast_title': 'podcast',
            'podcast_url': '', 'player_url': '', 'id': identity}
        write_json(download / 'episodes.json', [] if empty else [entry])
        transcript = download / f'{identity}.json'
        write_json(transcript, {'transcript': [{'start': 0.0, 'end': 1.0, 'text': text}]})
        write_json(download / 'manifest.json', {'version': 2, 'show': 'mecaniques-du-journalisme',
            'new_episode_count': 0 if empty else 1,
            'episodes': {'path': 'episodes.json'},
            'transcripts': [] if empty else [{'episode_id': identity, 'path': transcript.name}]})
        run_chunking(download / 'manifest.json', chunks / name)
        cache = root / f'cache-{name}'
        fixtures.EmbeddingJobTests().model(cache)
        output = root / f'embeddings-{name}'
        run_embedding(chunks / name / 'manifest.json', output, cache, encoder=fixtures.FakeEncoder())
        return job.prepare(output / 'manifest.json', chunks, downloads)

    def counts(self) -> tuple[int, int, int]:
        """Read committed completion, catalogue and vector counts from the test database."""
        connection = psycopg2.connect(self.dsn)
        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT (SELECT count(*) FROM import_run), (SELECT count(*) FROM episodes), (SELECT count(*) FROM chunk_embedding)')
                return cast(tuple[int, int, int], cursor.fetchone())
        finally:
            connection.close()

    def test_ten_episode_integration_assertions(self) -> None:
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
            def encode_formatted(self, formatted: list[str]) -> list[list[float]]:
                return [[1.0] + [0.0] * 255 for _ in formatted]
        class FakeTranscriptEncoder:
            def encode(self, texts: list[str]) -> list[list[float]]:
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
                embed_episodes(run, selection['show'], Path('/unused'), self.dsn, encoder=FakeTranscriptEncoder())
                embed_descriptions(run, selection['show'], Path('/unused'), self.dsn, encoder=FakeDescriptionEncoder())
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

    def test_cli_writes_run_result_after_commit(self) -> None:
        """The optional filesystem result records a completed transactional load."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prepared = self.fixture(root)
            result_file = root / 'run/database/result.json'
            arguments = ['database', '--embedding-manifest', str(root / 'embeddings-run/manifest.json'),
                '--chunk-root', str(root / 'chunks'), '--download-root', str(root / 'downloads'),
                '--result-file', str(result_file)]
            with patch('sys.argv', arguments), patch.dict(os.environ, {'RF_DATABASE_DSN': self.dsn}), patch('builtins.print'):
                job.main()
            record = json.loads(result_file.read_text())
            self.assertEqual(record['catalogue_episode_count'], len(prepared['catalogue']))
            self.assertEqual(record['chunk_count'], 1)
            job.verify_database(prepared, self.dsn)

    def test_shared_corpus_reuse_and_database_lineage(self) -> None:
        """Repeat unfinished acquisition without downloading/embedding twice, then load exact shared lineage."""
        import download.job as download_job
        from embedding.description_embedding import run_embedding as embed_descriptions
        from jobs.embedding.test.test_description_embedding import vectors
        from radiofrance.libs.artifacts.storage import CHUNK_DIRECTORY, EMBEDDING_DIRECTORY
        from jobs.download.test.test_download_job import episode
        identity = '11111111-1111-4111-8111-111111111111_5'
        row = episode(identity, 100)
        row['show'] = 'new-show'
        from radiofrance.libs.database.shows import resolve_shows
        resolve_shows({'shows': [], 'all_enabled': False,
            'new_show_url': ['https://www.radiofrance.fr/franceculture/podcasts/new-show']}, self.dsn)
        transcript: Transcript = {'transcript': [{'start': 0, 'end': 1, 'text': 'Texte partagé.'}]}
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / 'data'
            cache = Path(directory) / 'cache'
            fixtures.EmbeddingJobTests().model(cache)
            outputs: list[Path] = []
            for index in range(2):
                name = f'2026-11-03_14-30-0{index}-000000Z'
                download = data / 'runs' / name / 'new-show/download'
                with patch.object(download_job, 'fetch_all', return_value=iter([row])), patch.object(download_job, 'fetch_transcript', return_value=transcript) as fetch:
                    download_job.run_download(row['show'], download, 'test', 0, dsn=self.dsn, data_root=data,
                        show_url='https://www.radiofrance.fr/franceculture/podcasts/new-show')
                    self.assertEqual(fetch.call_count, 1 if index == 0 else 0)
                chunk = data / 'runs' / name / 'new-show/chunk'
                run_chunking(download / 'manifest.json', chunk, data_root=data)
                output = data / 'runs' / name / 'new-show/embedding'
                encoder = fixtures.FakeEncoder()
                with patch.object(encoder, 'encode', wraps=encoder.encode) as encode:
                    run_embedding(chunk / 'manifest.json', output, cache, encoder=encoder, data_root=data)
                    self.assertEqual(encode.call_count, 1 if index == 0 else 0)
                descriptions = data / 'runs' / name / 'new-show/description-embedding'
                embed_descriptions(download / 'manifest.json', descriptions, cache, encode=vectors, data_root=data)
                outputs.append(output)
                self.assertEqual(len(list(download.iterdir())), 1)
                self.assertEqual([p.name for p in chunk.iterdir()], ['manifest.json'])
                self.assertEqual({p.name for p in output.iterdir()}, {'manifest.json', 'progress.json'})
            self.assertEqual(len(list((data / 'transcripts').glob('*.json'))), 1)
            self.assertEqual(len(list((data / CHUNK_DIRECTORY).glob('*.csv'))), 1)
            self.assertEqual(len(list((data / EMBEDDING_DIRECTORY).glob('*.npy'))), 1)
            for output in outputs:
                prepared = job.prepare(output / 'manifest.json', data, data, output.parent / 'description-embedding/manifest.json')
                job.load(prepared, self.dsn)
                job.verify_database(prepared, self.dsn)
            self.assertEqual(self.counts(), (2, 1, 1))

    def test_incremental_json_download_advances_only_after_load(self) -> None:
        """Use real DB state across download, chunk, fake inference, load and a no-op retry."""
        import download.job as download_job
        from embedding.description_embedding import run_embedding as embed_descriptions
        from jobs.embedding.test.test_description_embedding import vectors
        from download.download_state import read_download_state
        from jobs.download.test.test_download_job import episode
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job.load(self.fixture(root, 'initial'), self.dsn)
            show = 'mecaniques-du-journalisme'
            before = read_download_state(show, self.dsn)
            timestamp = before['cutoff_timestamp']
            rows = [episode(before['existing_ids'][0], timestamp),
                    episode('22222222-2222-4222-8222-222222222222_5', timestamp),
                    episode('33333333-3333-4333-8333-333333333333_5', timestamp + 100)]
            for row in rows:
                row['show'] = show
            transcript: Transcript = {'transcript': [{'start': 0, 'end': 1, 'text': 'Nouvel épisode.'}]}
            download = root / 'downloads/delta'
            with patch.object(download_job, 'fetch_all', return_value=iter(rows)), patch.object(download_job, 'fetch_transcript', return_value=transcript):
                manifest = download_job.run_download(show, download, 'test', 0, dsn=self.dsn)
            self.assertEqual(manifest['new_episode_count'], 2)
            self.assertEqual(read_download_state(show, self.dsn), before)
            run_chunking(download / 'manifest.json', root / 'chunks/delta')
            cache = root / 'delta-cache'
            fixtures.EmbeddingJobTests().model(cache)
            run_embedding(root / 'chunks/delta/manifest.json', root / 'delta-embedding', cache,
                          encoder=fixtures.FakeEncoder())
            job.load(job.prepare(root / 'delta-embedding/manifest.json', root / 'chunks', root / 'downloads'), self.dsn)
            after = read_download_state(show, self.dsn)
            self.assertEqual(after['cutoff_timestamp'], timestamp + 100)
            self.assertEqual(after['episode_count'], 3)
            with patch.object(download_job, 'fetch_all', return_value=iter(rows[-1:])), patch.object(download_job, 'fetch_transcript') as fetch:
                result = download_job.run_download(show, root / 'downloads/retry', 'test', 0, dsn=self.dsn)
                self.assertEqual(result['new_episode_count'], 0)
                fetch.assert_not_called()

    def test_load_repeat_and_configuration_coexistence(self) -> None:
        """Commit a complete run, repeat without duplication and keep model variants separately."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prepared = self.fixture(root)
            self.assertFalse(job.load(prepared, self.dsn)['already_imported'])
            self.assertTrue(job.load(prepared, self.dsn)['already_imported'])
            self.assertEqual(self.counts(), (1, 1, 1))
            path = root / 'embeddings-run/manifest.json'
            manifest = json.loads(path.read_text())
            manifest['configuration']['threads'] = 2
            write_json(path, manifest)
            path.parent.rename(root / 'embeddings-variant')
            path = root / 'embeddings-variant/manifest.json'
            variant = job.prepare(path, root / 'chunks', root / 'downloads')
            job.load(variant, self.dsn)
            self.assertEqual(self.counts(), (2, 1, 2))
            chunk_path = root / 'chunks/run/manifest.json'
            chunk_manifest = json.loads(chunk_path.read_text())
            chunk_manifest['strategy']['target_size'] = 2000
            write_json(chunk_path, chunk_manifest)
            write_json(path, manifest)
            path.parent.rename(root / 'embeddings-strategy')
            path = root / 'embeddings-strategy/manifest.json'
            job.load(job.prepare(path, root / 'chunks', root / 'downloads'), self.dsn)
            self.assertEqual(self.counts(), (3, 1, 3))

    def test_conflict_rolls_back_catalogue_and_completion(self) -> None:
        """A changed immutable transcript rolls back earlier catalogue updates in the same transaction."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = self.fixture(root)
            job.load(original, self.dsn)
            conflict = self.fixture(root, 'different', text='Changed transcript and catalogue title')
            with self.assertRaisesRegex(ValueError, 'immutable transcript'):
                job.load(conflict, self.dsn)
            self.assertEqual(self.counts(), (1, 1, 1))
            connection = psycopg2.connect(self.dsn)
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT title FROM episodes')
                    self.assertEqual(cursor.fetchone(), ('Texte français.',))
            finally:
                connection.close()

    def test_database_failure_rolls_back_everything(self) -> None:
        """A vector constraint failure after inserting earlier records commits no partial data."""
        with tempfile.TemporaryDirectory() as directory:
            prepared = self.fixture(Path(directory))
            prepared['episodes'][0]['embeddings'][0]['embedding'] = [0.0] * 256
            with self.assertRaises(psycopg2.IntegrityError):
                job.load(prepared, self.dsn)
            self.assertEqual(self.counts(), (0, 0, 0))

    def test_empty_run_is_idempotent(self) -> None:
        """Record successful empty work explicitly and repeat without duplicate records."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prepared = self.fixture(root, empty=True)
            self.assertEqual(job.load(prepared, self.dsn)['chunk_count'], 0)
            self.assertEqual(self.counts(), (1, 0, 0))
            self.assertTrue(job.load(prepared, self.dsn)['already_imported'])
            self.assertEqual(self.counts(), (1, 0, 0))

    def test_verification_requires_committed_complete_import(self) -> None:
        """Verification never loads missing work or repairs missing vectors."""
        with tempfile.TemporaryDirectory() as directory:
            prepared = self.fixture(Path(directory))
            with self.assertRaisesRegex(ValueError, 'Committed import'):
                job.verify_database(prepared, self.dsn)
            self.assertEqual(self.counts(), (0, 0, 0))
            job.load(prepared, self.dsn)
            self.assertEqual(job.verify_database(prepared, self.dsn)['chunk_count'], 1)
            connection = psycopg2.connect(self.dsn)
            try:
                with connection:
                    with connection.cursor() as cursor:
                        cursor.execute('DELETE FROM chunk_embedding')
            finally:
                connection.close()
            with self.assertRaisesRegex(ValueError, 'row counts'):
                job.verify_database(prepared, self.dsn)
            self.assertEqual(self.counts(), (1, 1, 0))

    def test_verifier_transaction_forbids_writes(self) -> None:
        """PostgreSQL rejects writes even if verification accidentally attempts one."""
        with tempfile.TemporaryDirectory() as directory:
            prepared = self.fixture(Path(directory))
            job.load(prepared, self.dsn)
            def write(cursor: job.Cursor, source: job.Prepared) -> None:
                cursor.execute('DELETE FROM import_run')
            with patch.object(job, 'verify_committed', side_effect=write):
                with self.assertRaises(psycopg2.DatabaseError) as caught:
                    job.verify_database(prepared, self.dsn)
                self.assertEqual(caught.exception.pgcode, '25006')
            self.assertEqual(self.counts(), (1, 1, 1))

    def test_verification_rejects_changed_configuration(self) -> None:
        """A completion record cannot conceal modified strategy metadata."""
        with tempfile.TemporaryDirectory() as directory:
            prepared = self.fixture(Path(directory))
            job.load(prepared, self.dsn)
            connection = psycopg2.connect(self.dsn)
            try:
                with connection:
                    with connection.cursor() as cursor:
                        cursor.execute("UPDATE chunk_strategy SET configuration=jsonb_set(configuration, '{target_size}', '12345')")
            finally:
                connection.close()
            with self.assertRaisesRegex(ValueError, 'configuration mismatch'):
                job.verify_database(prepared, self.dsn)
            self.assertEqual(self.counts(), (1, 1, 1))

    def test_bad_lineage_and_unrecoverable_text(self) -> None:
        """Reject a missing source run and CSV text that cannot be reconstructed."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prepared = self.fixture(root)
            path = root / 'chunks/run/manifest.json'
            manifest = json.loads(path.read_text())
            original = path.read_bytes()
            manifest['source_run'] = 'missing-run'
            write_json(path, manifest)
            write_json(path, manifest)
            with self.assertRaises(ValueError):
                job.prepare(root / 'embeddings-run/manifest.json', root / 'chunks', root / 'downloads')
            self.assertEqual(self.counts(), (0, 0, 0))
            self.assertEqual(prepared['embeddings']['chunk_count'], 1)
            path.write_bytes(original)
            manifest = json.loads(original)
            csv_path = root / 'chunks/run' / manifest['chunks'][0]['path']
            with csv_path.open(newline='') as stream:
                rows = list(csv.reader(stream))
            rows[0][6] = 'Text absent from transcript'
            with csv_path.open('w', newline='') as stream:
                csv.writer(stream).writerows(rows)
            write_json(path, manifest)
            embedding_path = root / 'embeddings-run/manifest.json'
            embedding_manifest = json.loads(embedding_path.read_text())
            write_json(embedding_path, embedding_manifest)
            with self.assertRaisesRegex(ValueError, 'text/timestamps'):
                job.prepare(embedding_path, root / 'chunks', root / 'downloads')

    @unittest.skipUnless(os.environ.get('RF_TEST_EMBEDDING_MANIFEST'), 'optional representative sample')
    def test_representative_sample(self) -> None:
        """Load actual previously generated vectors without downloading or running an encoder."""
        prepared = job.prepare(Path(os.environ['RF_TEST_EMBEDDING_MANIFEST']), Path('data'), Path('data'))
        result = job.load(prepared, self.dsn)
        self.assertEqual(self.counts(), (1, len(prepared['catalogue']), prepared['embeddings']['chunk_count']))
        self.assertTrue(job.load(prepared, self.dsn)['already_imported'])
        self.assertEqual(job.verify_database(prepared, self.dsn)['chunk_count'], prepared['embeddings']['chunk_count'])
        print('Representative sample:', json.dumps(result))


if __name__ == '__main__':
    unittest.main()
