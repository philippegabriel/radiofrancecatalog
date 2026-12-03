"""Check the database-backed description embedding DAG configuration."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_description_embedding as stage


class DescriptionDagTests(unittest.TestCase):
    def test_container_configuration(self) -> None:
        """Use the embedding image, database command and private credentials."""
        self.assertEqual(stage.dag.task_ids, ['prepare_descriptions', 'embed'])
        self.assertEqual(stage.embed.entrypoint, ['python', '-m', 'embedding.description_database_job'])
        self.assertEqual(stage.embed.retries, 0)
        self.assertFalse(stage.embed.do_xcom_push)
        self.assertNotIn('PGPASSWORD', stage.embed.environment)
        self.assertIn('PGPASSWORD', stage.embed._private_environment)
        self.assertTrue(stage.embed.mounts[0]['ReadOnly'])
        self.assertTrue(stage.dag.doc_md)
        self.assertTrue(stage.embed.doc_md)

    def test_preflight(self) -> None:
        """Require model cache, database credentials and a selected run and show."""
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': 'test'}), patch.object(stage, 'CACHE_HOST', '/model-cache'):
            stage.prepare_descriptions.function({'database_run_id': 42, 'show': 'show'})
            for params in ({'database_run_id': 42}, {'show': 'show'}, {'database_run_id': 0, 'show': 'show'}):
                with self.assertRaises(ValueError):
                    stage.prepare_descriptions.function(params)
            with patch.object(stage, 'CACHE_HOST', ''):
                with self.assertRaises(ValueError):
                    stage.prepare_descriptions.function({'database_run_id': 42, 'show': 'show'})


if __name__ == '__main__':
    unittest.main()
