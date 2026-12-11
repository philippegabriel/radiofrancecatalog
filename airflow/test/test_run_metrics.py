"""Verify database-backed unified monitoring and observed throughput."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_pipeline as parent
from radiofrance.libs.database.run_metrics import ShowMetrics
from run_metrics import describe_metrics, run_totals


def default_metrics() -> ShowMetrics:
    """Supply a completed selection with provenance and exact chunk scope."""
    return {'selection_complete': True, 'episodes_generated': 0, 'transcripts_checked': 1,
        'transcripts_generated': 0, 'chunks_generated': 0, 'chunks_estimate': 10,
        'unchunked_transcripts': 0, 'model_known': True, 'episodes': 1, 'transcripts': 1,
        'chunks': 10, 'embeddings': 0, 'generated': 0, 'description_embeddings': 0,
        'descriptions_generated': 0, 'descriptions_eligible': 1}


def table_row(message: str, label: str) -> list[str]:
    """Extract a rendered row without depending on column padding."""
    line = next(line for line in message.splitlines() if line.startswith(label))
    heading, _, values = line.partition('|')
    return [heading.strip(), *re.split(r' {2,}', values.strip())]


class RunMetricsTests(unittest.TestCase):
    def test_format_and_totals(self) -> None:
        """Use the same four columns for all stages and count empty checks."""
        metrics: ShowMetrics = {**default_metrics(), 'episodes': 3, 'transcripts': 2,
            'transcripts_checked': 3, 'transcripts_generated': 1, 'episodes_generated': 1,
            'chunks': 100, 'chunks_estimate': 100, 'chunks_generated': 10,
            'embeddings': 40, 'generated': 10, 'description_embeddings': 2,
            'descriptions_generated': 1, 'descriptions_eligible': 3}
        message = describe_metrics('show', metrics, 2.0, 1.0)
        self.assertIn('Transcript embedding rate: 2.00/s', message)
        self.assertIn('Estimated duration: 31s', message)
        self.assertEqual(table_row(message, 'Episodes'), ['Episodes', '3', '2', '1', '0'])
        self.assertEqual(table_row(message, 'Transcripts'), ['Transcripts', '3', '2', '1', '0'])
        self.assertEqual(table_row(message, 'Chunks'), ['Chunks', '100', '90', '10', '0'])
        self.assertEqual(table_row(message, 'Transcript embed.'), ['Transcript embed.', '100', '30', '10', '60'])
        self.assertEqual(table_row(message, 'Description embed.'), ['Description embed.', '3', '1', '1', '1'])
        self.assertLess(message.index('Description embed.'), message.index('Transcript embed.'))
        self.assertLessEqual(max(map(len, message.splitlines())), 100)
        header, separator = message.splitlines()[1:3]
        self.assertIn(' | ', header)
        self.assertEqual(len(header), len(separator))
        self.assertEqual(set(separator), {'-', '+'})
        self.assertEqual(run_totals({'one': metrics, 'two': metrics})['chunks'], 200)

    def test_partial_duration_does_not_wait_for_description_rate(self) -> None:
        """Show a measured estimate while identifying the untimed next stage."""
        metrics = default_metrics()
        metrics.update(chunks=630, chunks_estimate=630, embeddings=557,
                       generated=400, descriptions_eligible=7, description_embeddings=2)
        self.assertIn('Estimated duration: 43s + untimed descriptions',
                      describe_metrics('show', metrics, 1.69))
        self.assertIn('Estimated duration: 46s', describe_metrics('show', metrics, 1.69, 2.0))
        metrics['embeddings'] = 630
        self.assertIn('Estimated duration: 2s', describe_metrics('show', metrics, 1.69, 2.0))
        metrics['description_embeddings'] = 7
        self.assertIn('Estimated duration: 0s', describe_metrics('show', metrics, 1.69, 2.0))

    def test_unknown_and_completed_embeddings(self) -> None:
        """Do not show zeros for unknown scope or unknown model compatibility."""
        metrics = default_metrics()
        metrics.update(selection_complete=False, model_known=False)
        message = describe_metrics('show', metrics)
        self.assertEqual(table_row(message, 'Episodes'),
            ['Episodes', 'Calculating…', 'Checking…', 'Checking…', 'Checking…'])
        metrics['selection_complete'] = True
        message = describe_metrics('show', metrics)
        self.assertEqual(table_row(message, 'Transcript embed.'),
            ['Transcript embed.', '10', 'Checking…', 'Checking…', 'Checking…'])
        self.assertFalse(run_totals({'show': metrics})['model_known'])
        metrics.update(model_known=True, embeddings=10, description_embeddings=1)
        self.assertIn('Estimated duration: 0s', describe_metrics('show', metrics))
        metrics['embeddings'] = 0
        self.assertIn('Estimated duration: Calculating…', describe_metrics('show', metrics))

    def test_estimated_chunks_and_missing_transcripts(self) -> None:
        """Label estimates until chunk sets exist; do not guess absent transcripts."""
        metrics = default_metrics()
        metrics.update(chunks=0, chunks_estimate=12, unchunked_transcripts=1)
        message = describe_metrics('show', metrics)
        self.assertEqual(table_row(message, 'Chunks'),
            ['Chunks', '12 (estimated)', '0', '0', '12 (estimated)'])
        metrics['transcripts_checked'] = 0
        self.assertEqual(table_row(describe_metrics('show', metrics), 'Chunks')[1], 'Calculating…')

    def test_monitor_reschedules_then_reports_failure(self) -> None:
        """Read run-scoped counts and keep failures visible in the parent log."""
        operator = parent.dag.get_task('monitor_run')
        self.assertEqual(operator.upstream_task_ids, {'select_shows'})
        self.assertEqual(operator.mode, 'reschedule')  # pyright: ignore[reportAttributeAccessIssue]
        run = 'manual__test'
        ti = MagicMock()
        ti.xcom_pull.return_value = None
        ti.get_task_states.return_value = {run: {'prepare_shows_0': 'success', 'select_embedding_shows': 'success', 'embed_shows_0': 'deferred', 'catalogue': None}}
        requests: list[parent.ShowRequest] = [{'trigger_run_id': 'child', 'conf': {'show': 'test-show',
            'show_url': 'https://example.org', 'database_run_id': 42, 'from_date': '2026-10-01', 'to_date': '2026-10-31'}}]
        metrics: ShowMetrics = {**default_metrics(), 'model_known': True, 'episodes': 1, 'transcripts': 1, 'chunks': 2, 'embeddings': 0,
            'generated': 0, 'description_embeddings': 0, 'descriptions_generated': 0, 'descriptions_eligible': 1}
        with patch.object(parent, 'get_current_context', return_value={'ti': ti}), \
             patch.object(parent, 'show_metrics', return_value=metrics) as read, \
             patch.object(parent, 'registry_dsn', return_value='test-dsn'), \
             patch.object(parent.Variable, 'get', return_value={}), patch.object(parent.Variable, 'set'), \
             patch.object(parent.Variable, 'delete'), redirect_stdout(StringIO()) as output:
            self.assertFalse(parent.monitor_run(requests, run).is_done)
            self.assertIn('Selected shows (1):\n  test-show', output.getvalue())
            self.assertIn('Date range (Europe/Paris): 2026-10-01 to 2026-10-31', output.getvalue())
            self.assertIn('Embedding server (Triton gRPC):', output.getvalue())
            self.assertIn('Rates below measure committed database results', output.getvalue())
            read.assert_called_with('test-dsn', 42, 'test-show')
            ti.get_task_states.return_value = {run: {'prepare_shows_0': 'failed', 'select_embedding_shows': 'success', 'embed_shows': 'skipped', 'catalogue': 'upstream_failed'}}
            self.assertTrue(parent.monitor_run(requests, run).is_done)
            self.assertIn('failed', output.getvalue())
            self.assertIn('Final metrics', output.getvalue())

    def test_monitor_logs_underlying_stage_failure_and_returns_it(self) -> None:
        """Expose the root error in the parent log and completion XCom."""
        ti = MagicMock()
        child = 'prepare__run__test-show'
        ti.get_task_states.side_effect = lambda **kwargs: {kwargs['run_ids'][0]: (
            {'chunk': 'failed', 'download': 'success'} if kwargs['dag_id'] == 'prepare_episodes' else
            {'prepare_shows_0': 'failed', 'select_embedding_shows': 'success',
             'embed_shows': 'skipped', 'catalogue': 'upstream_failed'})}
        requests: list[parent.ShowRequest] = [{'trigger_run_id': child, 'conf': {
            'show': 'test-show', 'show_url': 'https://example.org', 'database_run_id': 42}}]
        failure = '  FAILED: chunk\n    ValueError: Episode 218, segment 480: 443 tokens exceeds chunk limit 384'
        with patch.object(parent, 'get_current_context', return_value={'ti': ti}), \
             patch.object(parent, 'show_metrics', return_value=default_metrics()), \
             patch.object(parent, 'registry_dsn', return_value='test-dsn'), \
             patch.object(parent, 'failed_stage_messages', return_value={'chunk': failure}), \
             patch.object(parent.Variable, 'get', return_value={}), patch.object(parent.Variable, 'set'), \
             patch.object(parent.Variable, 'delete'), redirect_stdout(StringIO()) as output:
            result = parent.monitor_run(requests, 'run')
            self.assertTrue(result.is_done)
            self.assertIn('[test-show]\n' + failure, output.getvalue())
            assert result.xcom_value is not None
            self.assertIn('failure:test-show:prepare:chunk', result.xcom_value['failures'])

    def test_monitor_preserves_samples_across_reschedules(self) -> None:
        """Compute throughput from persisted samples and remove state on completion."""
        ti = MagicMock()
        ti.get_task_states.return_value = {'run': {'prepare_shows_0': 'success', 'select_embedding_shows': 'success', 'embed_shows_0': 'deferred', 'catalogue': None}}
        requests: list[parent.ShowRequest] = [{'trigger_run_id': 'child', 'conf': {'show': 'test-show',
            'show_url': 'https://example.org', 'database_run_id': 42}}]
        first: ShowMetrics = {**default_metrics(), 'model_known': True, 'episodes': 1, 'transcripts': 1, 'chunks': 20, 'embeddings': 0,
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
             patch.dict('os.environ', {'RF_EMBEDDING_ENDPOINT': '192.168.0.57:8001',
                                       'RF_EMBEDDING_CONCURRENCY': '4', 'RF_EMBEDDING_REQUEST_BATCH_SIZE': '2'}), \
             patch.object(parent.Variable, 'get', side_effect=lambda *args, **kwargs: stored.get('value', {})), \
             patch.object(parent.Variable, 'set', side_effect=save), \
             patch.object(parent.Variable, 'delete') as delete, redirect_stdout(StringIO()) as output:
            self.assertFalse(parent.monitor_run(requests, 'run').is_done)
            self.assertFalse(parent.monitor_run(requests, 'run').is_done)
            self.assertFalse(parent.monitor_run(requests, 'run').is_done)
            self.assertIn('Transcript embedding rate: 1.00/s', output.getvalue())
            self.assertEqual(output.getvalue().count('Selected shows (1):\n  test-show'), 1)
            self.assertEqual(output.getvalue().count('Embedding server (Triton gRPC): 192.168.0.57:8001'), 1)
            self.assertIn('Concurrent requests: 4   Texts per request: 2', output.getvalue())
            ti.get_task_states.return_value = {'run': {'prepare_shows_0': 'success', 'select_embedding_shows': 'success', 'embed_shows_0': 'success', 'catalogue': 'success'}}
            self.assertTrue(parent.monitor_run(requests, 'run').is_done)
            delete.assert_called_once_with('radiofrance_monitor_42')

    def test_monitor_waits_for_embeddings_after_another_show_failed_preparation(self) -> None:
        """Do not finish early when catalogue is already blocked by a different show."""
        ti = MagicMock()
        ti.get_task_states.return_value = {'run': {'prepare_shows_0': 'failed',
            'prepare_shows_1': 'success', 'select_embedding_shows': 'success',
            'embed_shows_0': 'deferred', 'catalogue': 'upstream_failed'}}
        requests: list[parent.ShowRequest] = [{'trigger_run_id': f'prepare__run__{show}',
            'conf': {'show': show, 'show_url': 'https://example.org', 'database_run_id': 42}}
            for show in ('one', 'two')]
        with patch.object(parent, 'get_current_context', return_value={'ti': ti}), \
             patch.object(parent, 'show_metrics', side_effect=lambda *args: default_metrics()), \
             patch.object(parent, 'registry_dsn', return_value='test-dsn'), \
             patch.object(parent.Variable, 'get', return_value={}), patch.object(parent.Variable, 'set'), \
             patch.object(parent.Variable, 'delete') as delete, redirect_stdout(StringIO()):
            self.assertFalse(parent.monitor_run(requests, 'run').is_done)
            delete.assert_not_called()
            ti.get_task_states.return_value['run']['embed_shows_0'] = 'success'
            self.assertTrue(parent.monitor_run(requests, 'run').is_done)
            delete.assert_called_once()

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
