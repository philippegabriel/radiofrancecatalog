"""Check database-backed transcript embedding DAG configuration."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_transcript_embedding as dag_module


class EmbeddingDagTests(unittest.TestCase):
    def test_container_configuration(self) -> None:
        """Use the embedding image, database command, private credentials and read-only model."""
        self.assertEqual(dag_module.dag.task_ids, ['prepare_embedding', 'embed'])
        operator = dag_module.embed
        self.assertEqual(operator.entrypoint, ['python', '-m', 'embedding.transcript_database_job'])
        self.assertEqual(operator.retries, 0)
        self.assertFalse(operator.do_xcom_push)
        self.assertNotIn('PGPASSWORD', operator.environment)
        self.assertIn('PGPASSWORD', operator._private_environment)
        self.assertTrue(operator.mounts[0]['ReadOnly'])
        self.assertTrue(dag_module.dag.doc_md)
        self.assertTrue(operator.doc_md)

    def test_preflight(self) -> None:
        """Require model cache, database credentials and a selected run and show."""
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': 'test'}), patch.object(dag_module, 'CACHE_HOST', '/model-cache'):
            dag_module.prepare_embedding.function({'database_run_id': 42, 'show': 'show'})
            for params in ({'database_run_id': 42}, {'show': 'show'}, {'database_run_id': 0, 'show': 'show'}):
                with self.assertRaises(ValueError):
                    dag_module.prepare_embedding.function(params)
            with patch.object(dag_module, 'CACHE_HOST', ''):
                with self.assertRaises(ValueError):
                    dag_module.prepare_embedding.function({'database_run_id': 42, 'show': 'show'})


if __name__ == '__main__':
    unittest.main()
