"""Test configuration and ordering of the transcript download stage."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_transcript as dag_module


class TranscriptDagTests(unittest.TestCase):
    def test_container_configuration(self) -> None:
        """Use the download image, the transcript command and private credentials."""
        self.assertEqual(dag_module.dag.task_ids, ['prepare_transcript', 'download_transcripts'])
        operator = dag_module.acquire
        self.assertEqual(operator.image, 'radiofrance-download:dev')
        self.assertEqual(operator.entrypoint, ['python', '-m', 'download.transcripts'])
        self.assertEqual(operator.retries, 0)
        self.assertFalse(operator.do_xcom_push)
        self.assertNotIn('PGPASSWORD', operator.environment)
        self.assertIn('PGPASSWORD', operator._private_environment)
        self.assertTrue(dag_module.dag.doc_md)
        self.assertTrue(operator.doc_md)

    def test_preflight(self) -> None:
        """Reject missing run selection and database credentials."""
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': 'test'}):
            dag_module.prepare_transcript.function({'database_run_id': 42, 'show': 'show'})
            for params in ({'database_run_id': 42}, {'show': 'show'}, {'database_run_id': 0, 'show': 'show'}):
                with self.assertRaises(ValueError):
                    dag_module.prepare_transcript.function(params)
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': ''}):
            with self.assertRaises(ValueError):
                dag_module.prepare_transcript.function({'database_run_id': 42, 'show': 'show'})


if __name__ == '__main__':
    unittest.main()
