"""Check database-backed chunk DAG configuration."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_chunk as dag_module


class ChunkDagTests(unittest.TestCase):
    def test_container_configuration(self) -> None:
        """Use the chunk image, database command and private credentials."""
        self.assertEqual(dag_module.dag.task_ids, ['prepare_chunking', 'chunk'])
        operator = dag_module.chunk
        self.assertEqual(operator.image, 'radiofrance-chunk:dev')
        self.assertEqual(operator.entrypoint, ['python', '-m', 'chunking.database_job'])
        self.assertEqual(operator.retries, 0)
        self.assertFalse(operator.do_xcom_push)
        self.assertNotIn('PGPASSWORD', operator.environment)
        self.assertIn('PGPASSWORD', operator._private_environment)
        self.assertTrue(dag_module.dag.doc_md)
        self.assertTrue(operator.doc_md)
        self.assertEqual(operator.environment['HF_HUB_CACHE'], '/models')
        self.assertEqual(len(operator.mounts), 1)
        self.assertEqual(operator.mounts[0]['Target'], '/models')
        self.assertTrue(operator.mounts[0]['ReadOnly'])

    def test_preflight(self) -> None:
        """Require the database credentials and an explicit run and show."""
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': 'test'}):
            dag_module.prepare_chunking.function({'database_run_id': 42, 'show': 'show'})
            for params in ({'database_run_id': 42}, {'show': 'show'}, {'database_run_id': 0, 'show': 'show'}):
                with self.assertRaises(ValueError):
                    dag_module.prepare_chunking.function(params)
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': ''}):
            with self.assertRaises(ValueError):
                dag_module.prepare_chunking.function({'database_run_id': 42, 'show': 'show'})


if __name__ == '__main__':
    unittest.main()
