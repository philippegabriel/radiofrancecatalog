"""Check the database-backed transcript embedding DAG configuration."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from airflow.providers.standard.operators.python import PythonOperator

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_transcript_embedding as stage


class TranscriptDagTests(unittest.TestCase):
    def test_task_configuration(self) -> None:
        """Run inside Airflow without a job container or model-cache dependency."""
        self.assertEqual(stage.dag.task_ids, ['prepare_embedding', 'embed'])
        operator = stage.dag.get_task('embed')
        assert isinstance(operator, PythonOperator)
        self.assertEqual(operator.retries, 0)
        self.assertFalse(operator.do_xcom_push)
        self.assertFalse(hasattr(operator, 'image'))
        self.assertTrue(stage.dag.doc_md)
        self.assertTrue(operator.python_callable.__doc__)

    def test_preflight(self) -> None:
        """Require database credentials, valid endpoint and selected run and show."""
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': 'test', 'RF_HF_HUB_CACHE': '',
                                    'RF_EMBEDDING_ENDPOINT': 'embeddingserver:8001'}):
            stage.prepare_embedding.function({'database_run_id': 42, 'show': 'show'})
            for params in ({'database_run_id': 42}, {'show': 'show'}, {'database_run_id': 0, 'show': 'show'}):
                with self.assertRaises(ValueError):
                    stage.prepare_embedding.function(params)
            with patch.dict(os.environ, {'RF_EMBEDDING_ENDPOINT': 'http://invalid'}):
                with self.assertRaises(ValueError):
                    stage.prepare_embedding.function({'database_run_id': 42, 'show': 'show'})

    def test_task_calls_async_job(self) -> None:
        """Pass the run scope and private DSN to the async transcript job."""
        from unittest.mock import AsyncMock
        with patch('embedding.transcript_database_job.embed_episodes', new_callable=AsyncMock) as generate, \
             patch.object(stage, 'registry_dsn', return_value='private-dsn'):
            stage.embed_transcripts.function({'database_run_id': 42, 'show': 'show'})
        generate.assert_awaited_once_with(42, 'show', 'private-dsn')


if __name__ == '__main__':
    unittest.main()
