"""Check the database-backed episode download DAG's configuration."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_download as dag_module


class DownloadTests(unittest.TestCase):
    def test_container_uses_database_run_and_private_credentials(self) -> None:
        """Pass the run ID and key mount without returning secrets or artifacts."""
        self.assertEqual(dag_module.dag.task_ids, ['prepare_download', 'download'])
        operator = dag_module.download
        self.assertEqual(operator.upstream_task_ids, {'prepare_download'})
        self.assertEqual(operator.retries, 0)
        self.assertFalse(operator.do_xcom_push)
        self.assertEqual(operator.entrypoint, ['python', '-m', 'download.episodes'])
        assert isinstance(operator.command, list)
        self.assertIn('--database-run-id', operator.command)
        self.assertIn('--api-key-file', operator.command)
        self.assertNotIn('PGPASSWORD', operator.environment)
        self.assertIn('PGPASSWORD', operator._private_environment)
        self.assertTrue({m['Target']: m for m in operator.mounts}['/run/secrets/radiofrance-api-key']['ReadOnly'])

    def test_preflight_requires_run_and_database_settings(self) -> None:
        """Fail before starting a container if run ID, show or credentials are absent."""
        with patch.dict(os.environ, {'RF_PROJECT_ROOT': '/host/project', 'RF_DATABASE_PASSWORD': 'test'}), patch.object(dag_module, 'HOST', '/host/project'):
            dag_module.prepare_download.function({'database_run_id': 42, 'show': 'new-show'})
            for options in ({'show': 'new-show'}, {'database_run_id': 0, 'show': 'new-show'}, {'database_run_id': 42}):
                with self.assertRaises(ValueError):
                    dag_module.prepare_download.function(options)
            with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': ''}):
                with self.assertRaisesRegex(ValueError, 'RF_DATABASE_PASSWORD'):
                    dag_module.prepare_download.function({'database_run_id': 42, 'show': 'new-show'})


if __name__ == '__main__':
    unittest.main()
