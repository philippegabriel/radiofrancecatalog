"""Check multi-show selection, serialized coordinator runs and explicit stage handoffs."""

import copy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_pipeline as parent
import process_episodes as pipeline


class XcomReader:
    """Expose the small coordinator output to the real Jinja renderer."""

    def __init__(self, state: pipeline.PipelineRuns) -> None:
        self.state = state

    def xcom_pull(self, task_ids: str) -> pipeline.PipelineRuns:
        assert task_ids == 'prepare_pipeline'
        return self.state


class PipelineTests(unittest.TestCase):
    def test_processing_has_no_task_or_dag_deadlines(self) -> None:
        """Large historical runs are not capped by stage, coordinator or parent limits."""
        import radiofrance_download
        import radiofrance_chunk
        import radiofrance_transcript
        import radiofrance_transcript_embedding
        import radiofrance_description_embedding
        for dag in (parent.dag, pipeline.dag, radiofrance_download.dag, radiofrance_transcript.dag, radiofrance_chunk.dag,
                    radiofrance_transcript_embedding.dag, radiofrance_description_embedding.dag):
            self.assertIsNone(dag.dagrun_timeout, dag.dag_id)
            for operator in dag.tasks:
                self.assertIsNone(operator.execution_timeout, f'{dag.dag_id}.{operator.task_id}')

    def test_parent_resolves_and_queues_registry_selection(self) -> None:
        """Freeze public registry output and keep catalogue behind all mapped show successes."""
        self.assertEqual(parent.dag.task_ids, ['select_shows', 'process_shows', 'catalogue', 'monitor_run'])
        self.assertEqual(parent.dag.get_task('catalogue').upstream_task_ids, {'process_shows'})
        self.assertEqual(parent.dag.params['shows'], [])
        self.assertFalse(parent.dag.params['all_enabled'])
        self.assertEqual(parent.dag.params.get_param('shows').schema['examples'], parent.SHOW_CHOICES)
        self.assertEqual(pipeline.dag.params.get_param('show').schema['examples'], pipeline.SHOW_CHOICES)
        self.assertNotIn('enum', pipeline.dag.params.get_param('show').schema)
        selected = [{'slug': 'new-show', 'url': 'https://www.radiofrance.fr/franceculture/podcasts/new-show', 'enabled': True}]
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': 'test'}), patch.object(parent, 'create_or_get_run', return_value={'id': 42, 'shows': selected}) as resolve:
            requests = parent.select_shows.function({'shows': [], 'all_enabled': False,
                'new_show_url': [selected[0]['url']]}, 'manual__2026-11-03T14:30:00+00:00')
        self.assertEqual(resolve.call_args.args[2]['new_show_url'], [selected[0]['url']])
        self.assertEqual(requests[0]['conf'], {'show': 'new-show', 'show_url': selected[0]['url'], 'database_run_id': 42})
        self.assertEqual(resolve.call_args.args[1], 'manual__2026-11-03T14:30:00+00:00')
        self.assertNotIn('password', str(requests))
        self.assertEqual(pipeline.dag.max_active_runs, 1)
        self.assertEqual(pipeline.dag.dag_id, 'process_episodes')
        self.assertEqual(parent.shows.partial_kwargs['trigger_dag_id'], 'process_episodes')

    def test_date_range_validation_and_child_handoff(self) -> None:
        """Freeze dates in the parent run and pass the database run ID to children."""
        programmes = [{'slug': 'new-show', 'url': 'https://www.radiofrance.fr/franceculture/podcasts/new-show', 'enabled': True}]
        options: dict[str, object] = {'shows': ['new-show'], 'all_enabled': False, 'new_show_url': [],
            'from_date': '2026-10-01', 'to_date': '2026-10-31'}
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': 'test'}), patch.object(parent, 'create_or_get_run', return_value={'id': 42, 'shows': programmes}) as resolve:
            requests = parent.select_shows.function(options, 'manual__2026-11-04T12:00:00+00:00')
            self.assertEqual(requests[0]['conf'].get('from_date'), '2026-10-01')
            self.assertEqual(requests[0]['conf'].get('to_date'), '2026-10-31')
            resolve.reset_mock()
            options['from_date'] = '2026-11-01'
            with self.assertRaises(ValueError):
                parent.select_shows.function(options, 'manual__test')
            resolve.assert_not_called()
        params = {'show': 'new-show', 'show_url': programmes[0]['url'], 'database_run_id': '42'}
        state = pipeline.prepare_pipeline.function('manual__2026-11-04T12:00:00+00:00', params)
        download = copy.copy(pipeline.download)
        download.render_template_fields({'ti': XcomReader(state), 'params': params})
        assert download.conf is not None
        self.assertEqual(download.conf['database_run_id'], '42')
        self.assertEqual(download.conf['show'], 'new-show')

    def test_single_show_selection_uses_registered_url_when_blank(self) -> None:
        """Select an existing show without manually copying its URL into the form."""
        url = 'https://www.radiofrance.fr/franceculture/podcasts/new-show'
        with patch.object(pipeline, 'resolve_shows', return_value=[{'slug': 'new-show', 'url': url, 'enabled': True}]):
            state = pipeline.prepare_pipeline.function('manual__2026-11-03T14:30:00+00:00', {'show': 'new-show', 'show_url': ''})
        self.assertTrue(state['download'].endswith('__download'))

    def test_order_waiting_and_failure_boundaries(self) -> None:
        """Serialize a whole show, defer stage waits, and never reset existing child runs."""
        self.assertEqual(pipeline.dag.task_ids, ['prepare_pipeline', 'download', 'transcript', 'chunk', 'description_embedding', 'transcript_embedding'])
        previous = 'prepare_pipeline'
        for operator in (pipeline.download, pipeline.transcript, pipeline.chunk, pipeline.description_embedding, pipeline.transcript_embedding):
            self.assertEqual(operator.upstream_task_ids, {previous})
            self.assertTrue(operator.wait_for_completion)
            self.assertTrue(operator.deferrable)
            self.assertTrue(operator.fail_when_dag_is_paused)
            self.assertFalse(operator.reset_dag_run)
            self.assertFalse(operator.skip_when_already_exists)
            self.assertTrue(operator.doc_md)
            previous = operator.task_id

    def test_rendered_child_handoffs_are_isolated(self) -> None:
        """Pass the show and database run ID to every distinct stage run."""
        run = 'shows__manual__2026-11-03T14:30:00.123456+00:00__new-show'
        params = {'show': 'new-show', 'show_url': 'https://www.radiofrance.fr/franceculture/podcasts/new-show',
                  'database_run_id': '42'}
        state = pipeline.prepare_pipeline.function(run, params)
        stages: list[tuple[pipeline.TriggerDagRunOperator, pipeline.Stage]] = [
            (pipeline.download, 'download'), (pipeline.transcript, 'transcript'), (pipeline.chunk, 'chunk'),
            (pipeline.transcript_embedding, 'transcript_embedding'), (pipeline.description_embedding, 'description_embedding')]
        for operator, stage in stages:
            rendered = copy.copy(operator)
            rendered.render_template_fields({'ti': XcomReader(state), 'params': params})
            self.assertEqual(rendered.trigger_run_id, state[stage])
            assert rendered.conf is not None
            self.assertEqual(rendered.conf['show'], 'new-show')
            self.assertEqual(rendered.conf['database_run_id'], '42')
        self.assertEqual(pipeline.description_embedding.upstream_task_ids, {'chunk'})
        self.assertEqual(pipeline.transcript_embedding.upstream_task_ids, {'description_embedding'})
        self.assertEqual(pipeline.description_embedding.trigger_dag_id, 'radiofrance_description_embedding')
        with patch.object(parent, 'export_catalogue', return_value={'episode_count': 3, 'shows': {'test': 3}}) as export, \
             patch.object(parent, 'registry_dsn', return_value='test-dsn'):
            parent.catalogue.function()
        export.assert_called_once_with(Path('/opt/radiofrance/catalogue'), dsn='test-dsn', replace=True)
