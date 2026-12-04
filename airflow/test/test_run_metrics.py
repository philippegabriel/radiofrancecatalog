"""Verify database-backed unified monitoring and observed throughput."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_pipeline as parent
from radiofrance.libs.database.run_metrics import ShowMetrics
from run_metrics import describe_metrics, run_totals


class RunMetricsTests(unittest.TestCase):
    def test_format_and_totals(self) -> None:
        """Report committed results and label observed throughput honestly."""
        metrics: ShowMetrics = {'episodes': 3, 'transcripts': 2, 'chunks': 100, 'embeddings': 40,
            'generated': 10, 'description_embeddings': 2, 'descriptions_generated': 1, 'descriptions_eligible': 3}
        message = describe_metrics('show', metrics, 2.0)
        self.assertIn('observed embedding commit throughput 2.00/s', message)
        self.assertIn('estimated remaining 30s', message)
        self.assertEqual(run_totals({'one': metrics, 'two': metrics})['chunks'], 200)

    def test_monitor_reschedules_then_reports_failure(self) -> None:
        """Read run-scoped counts and keep failures visible in the parent log."""
        operator = parent.dag.get_task('monitor_run')
        self.assertEqual(operator.upstream_task_ids, {'select_shows'})
        self.assertEqual(operator.mode, 'reschedule')  # pyright: ignore[reportAttributeAccessIssue]
        run = 'manual__test'
        ti = MagicMock()
        ti.xcom_pull.return_value = None
        ti.get_task_states.return_value = {run: {'process_shows_0': 'deferred', 'catalogue': None}}
        requests: list[parent.ShowRequest] = [{'trigger_run_id': 'child', 'conf': {'show': 'test-show',
            'show_url': 'https://example.org', 'database_run_id': 42, 'from_date': '2026-10-01', 'to_date': '2026-10-31'}}]
        metrics: ShowMetrics = {'episodes': 1, 'transcripts': 1, 'chunks': 2, 'embeddings': 0,
            'generated': 0, 'description_embeddings': 0, 'descriptions_generated': 0, 'descriptions_eligible': 1}
        with patch.object(parent, 'get_current_context', return_value={'ti': ti}), \
             patch.object(parent, 'show_metrics', return_value=metrics) as read, \
             patch.object(parent, 'registry_dsn', return_value='test-dsn'), \
             patch.object(parent.Variable, 'get', return_value={}), patch.object(parent.Variable, 'set'), \
             patch.object(parent.Variable, 'delete'), redirect_stdout(StringIO()) as output:
            self.assertFalse(parent.monitor_run(requests, run).is_done)
            self.assertIn('Selected shows (1): test-show', output.getvalue())
            self.assertIn('Date range (Europe/Paris): 2026-10-01 to 2026-10-31', output.getvalue())
            read.assert_called_with('test-dsn', 42, 'test-show')
            ti.get_task_states.return_value = {run: {'process_shows_0': 'failed', 'catalogue': 'upstream_failed'}}
            self.assertTrue(parent.monitor_run(requests, run).is_done)
            self.assertIn('failed', output.getvalue())
            self.assertIn('Final metrics', output.getvalue())

    def test_monitor_preserves_samples_across_reschedules(self) -> None:
        """Compute throughput from persisted samples and remove state on completion."""
        ti = MagicMock()
        ti.get_task_states.return_value = {'run': {'process_shows_0': 'deferred', 'catalogue': None}}
        requests: list[parent.ShowRequest] = [{'trigger_run_id': 'child', 'conf': {'show': 'test-show',
            'show_url': 'https://example.org', 'database_run_id': 42}}]
        first: ShowMetrics = {'episodes': 1, 'transcripts': 1, 'chunks': 20, 'embeddings': 0,
            'generated': 0, 'description_embeddings': 0, 'descriptions_generated': 0, 'descriptions_eligible': 1}
        second: ShowMetrics = {**first, 'embeddings': 10, 'generated': 10}
        stored: dict[str, object] = {}

        def save(key: str, value: object, *, serialize_json: bool) -> None:
            self.assertEqual(key, 'radiofrance_monitor_42')
            self.assertTrue(serialize_json)
            stored['value'] = value

        with patch.object(parent, 'get_current_context', return_value={'ti': ti}), \
             patch.object(parent, 'show_metrics', side_effect=[first, first, second, second]), \
             patch.object(parent, 'registry_dsn', return_value='test-dsn'), \
             patch.object(parent.time, 'time', side_effect=[100.0, 105.0, 110.0, 120.0]), \
             patch.object(parent.Variable, 'get', side_effect=lambda *args, **kwargs: stored.get('value', {})), \
             patch.object(parent.Variable, 'set', side_effect=save), \
             patch.object(parent.Variable, 'delete') as delete, redirect_stdout(StringIO()) as output:
            self.assertFalse(parent.monitor_run(requests, 'run').is_done)
            self.assertFalse(parent.monitor_run(requests, 'run').is_done)
            self.assertFalse(parent.monitor_run(requests, 'run').is_done)
            self.assertIn('observed embedding commit throughput 1.00/s', output.getvalue())
            self.assertEqual(output.getvalue().count('Selected shows (1): test-show'), 1)
            ti.get_task_states.return_value = {'run': {'process_shows_0': 'success', 'catalogue': 'success'}}
            self.assertTrue(parent.monitor_run(requests, 'run').is_done)
            delete.assert_called_once_with('radiofrance_monitor_42')

    def test_monitor_has_no_deadline(self) -> None:
        """Do not time out even after a long running episode."""
        import copy
        import math
        from datetime import datetime, timedelta, timezone
        from airflow.exceptions import AirflowRescheduleException
        operator = copy.copy(parent.dag.get_task('monitor_run'))
        assert isinstance(operator, parent.UnboundedMonitorSensor)
        ti = MagicMock()
        ti.get_first_reschedule_date.return_value = datetime.now(timezone.utc) - timedelta(days=365)
        with patch.object(operator, 'poke', return_value=False):
            with self.assertRaises(AirflowRescheduleException):
                operator.execute({'ti': ti})
        self.assertEqual(operator.timeout, math.inf)


if __name__ == '__main__':
    unittest.main()
