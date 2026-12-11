"""Check multi-show selection, serialized coordinator runs and explicit stage handoffs."""

import copy
import os
from pathlib import Path
import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
import radiofrance_pipeline as parent
import prepare_episodes as preparation
import embed_episodes as embedding
import show_stages as stages
from ci.integration import AirflowClient, verify_phase_order


class XcomReader:
    """Expose the small coordinator output to the real Jinja renderer."""

    def __init__(self, state: stages.PipelineRuns) -> None:
        self.state = state

    def xcom_pull(self, task_ids: str) -> stages.PipelineRuns:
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
        for dag in (parent.dag, preparation.dag, embedding.dag, radiofrance_download.dag, radiofrance_transcript.dag, radiofrance_chunk.dag,
                    radiofrance_transcript_embedding.dag, radiofrance_description_embedding.dag):
            self.assertIsNone(dag.dagrun_timeout, dag.dag_id)
            for operator in dag.tasks:
                self.assertIsNone(operator.execution_timeout, f'{dag.dag_id}.{operator.task_id}')

    def test_parent_resolves_and_queues_registry_selection(self) -> None:
        """Freeze public registry output and keep catalogue behind all mapped show successes."""
        self.assertEqual(parent.dag.task_ids, ['select_shows', 'prepare_shows', 'select_embedding_shows', 'embed_shows', 'catalogue', 'monitor_run'])
        self.assertEqual(parent.dag.get_task('catalogue').upstream_task_ids, {'prepare_shows', 'embed_shows'})
        self.assertEqual(parent.dag.params['shows'], [])
        self.assertFalse(parent.dag.params['all_enabled'])
        self.assertEqual(parent.dag.params.get_param('shows').schema['examples'], parent.SHOW_CHOICES)
        self.assertEqual(preparation.dag.params.get_param('show').schema['examples'], parent.SHOW_CHOICES)
        self.assertNotIn('enum', preparation.dag.params.get_param('show').schema)
        selected = [{'slug': 'new-show', 'url': 'https://www.radiofrance.fr/franceculture/podcasts/new-show', 'enabled': True}]
        with patch.dict(os.environ, {'RF_DATABASE_PASSWORD': 'test'}), patch.object(parent, 'create_or_get_run', return_value={'id': 42, 'shows': selected}) as resolve:
            requests = parent.select_shows.function({'shows': [], 'all_enabled': False,
                'new_show_url': [selected[0]['url']]}, 'manual__2026-11-03T14:30:00+00:00')
        self.assertEqual(resolve.call_args.args[2]['new_show_url'], [selected[0]['url']])
        self.assertEqual(requests[0]['conf'], {'show': 'new-show', 'show_url': selected[0]['url'], 'database_run_id': 42})
        self.assertEqual(resolve.call_args.args[1], 'manual__2026-11-03T14:30:00+00:00')
        self.assertNotIn('password', str(requests))
        self.assertEqual(preparation.dag.max_active_runs, 1)
        self.assertEqual(preparation.dag.dag_id, 'prepare_episodes')
        self.assertEqual(embedding.dag.max_active_runs, 1)
        self.assertEqual(parent.preparations.partial_kwargs['trigger_dag_id'], 'prepare_episodes')
        self.assertEqual(parent.embeddings.partial_kwargs['trigger_dag_id'], 'embed_episodes')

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
        state = preparation.prepare_pipeline.function('manual__2026-11-04T12:00:00+00:00', params)
        download = copy.copy(preparation.download)
        download.render_template_fields({'ti': XcomReader(state), 'params': params})
        assert download.conf is not None
        self.assertEqual(download.conf['database_run_id'], '42')
        self.assertEqual(download.conf['show'], 'new-show')

    def test_single_show_selection_uses_registered_url_when_blank(self) -> None:
        """Select an existing show without manually copying its URL into the form."""
        url = 'https://www.radiofrance.fr/franceculture/podcasts/new-show'
        with patch.object(stages, 'resolve_shows', return_value=[{'slug': 'new-show', 'url': url, 'enabled': True}]):
            state = preparation.prepare_pipeline.function('manual__2026-11-03T14:30:00+00:00', {'show': 'new-show', 'show_url': ''})
        self.assertTrue(state['download'].endswith('__download'))

    def test_order_waiting_and_failure_boundaries(self) -> None:
        """Keep a global preparation barrier, serial phase chains and propagated failures."""
        self.assertEqual(preparation.dag.task_ids, ['prepare_pipeline', 'download', 'transcript', 'chunk'])
        self.assertEqual(embedding.dag.task_ids, ['prepare_pipeline', 'description_embedding', 'transcript_embedding'])
        for coordinator in (preparation.dag, embedding.dag):
            previous = 'prepare_pipeline'
            for operator in coordinator.tasks[1:]:
                assert isinstance(operator, stages.TriggerDagRunOperator)
                self.assertEqual(operator.upstream_task_ids, {previous})
                self.assertTrue(operator.wait_for_completion)
                self.assertTrue(operator.deferrable)
                self.assertTrue(operator.fail_when_dag_is_paused)
                self.assertFalse(operator.reset_dag_run)
                self.assertFalse(operator.skip_when_already_exists)
                self.assertTrue(operator.doc_md)
                previous = operator.task_id
        self.assertEqual(parent.dag.get_task('select_embedding_shows').upstream_task_ids,
                         {'select_shows', 'prepare_shows'})
        self.assertEqual(parent.dag.get_task('select_embedding_shows').trigger_rule, 'all_done')
        self.assertEqual(parent.dag.get_task('embed_shows').upstream_task_ids, {'select_embedding_shows'})
        self.assertEqual(parent.dag.get_task('catalogue').trigger_rule, 'all_success')

    def test_rendered_child_handoffs_are_isolated(self) -> None:
        """Pass the show and database run ID to every distinct stage run."""
        run = 'shows__manual__2026-11-03T14:30:00.123456+00:00__new-show'
        params = {'show': 'new-show', 'show_url': 'https://www.radiofrance.fr/franceculture/podcasts/new-show',
                  'database_run_id': '42'}
        state = preparation.prepare_pipeline.function(run, params)
        operators: list[tuple[stages.TriggerDagRunOperator, stages.Stage]] = [
            (preparation.download, 'download'), (preparation.transcript, 'transcript'), (preparation.chunk, 'chunk'),
            (embedding.transcript_embedding, 'transcript_embedding'), (embedding.description_embedding, 'description_embedding')]
        for operator, stage in operators:
            rendered = copy.copy(operator)
            rendered.render_template_fields({'ti': XcomReader(state), 'params': params})
            self.assertEqual(rendered.trigger_run_id, state[stage])
            assert rendered.conf is not None
            self.assertEqual(rendered.conf['show'], 'new-show')
            self.assertEqual(rendered.conf['database_run_id'], '42')
        self.assertEqual(embedding.description_embedding.upstream_task_ids, {'prepare_pipeline'})
        self.assertEqual(embedding.transcript_embedding.upstream_task_ids, {'description_embedding'})
        self.assertEqual(embedding.description_embedding.trigger_dag_id, 'radiofrance_description_embedding')
        with patch.object(parent, 'export_catalogue', return_value={'episode_count': 3, 'shows': {'test': 3}}) as export, \
             patch.object(parent, 'registry_dsn', return_value='test-dsn'):
            parent.catalogue.function()
        export.assert_called_once_with(Path('/opt/radiofrance/catalogue'), dsn='test-dsn', replace=True)

    def test_phase_barrier_preserves_successful_shows_after_preparation_failure(self) -> None:
        """Wait for all preparations, then embed only successful shows with the original scope."""
        requests: list[parent.ShowRequest] = [
            {'trigger_run_id': f'prepare__run__{show}', 'conf': {'show': show,
             'show_url': f'https://www.radiofrance.fr/franceculture/podcasts/{show}',
             'database_run_id': 42, 'from_date': '2026-10-01'}} for show in ('one', 'two')]
        ti = MagicMock()
        with patch.object(parent, 'get_current_context', return_value={'ti': ti}):
            ti.get_task_states.return_value = {'run': {'prepare_shows_0': 'success', 'prepare_shows_1': 'running'}}
            with self.assertRaisesRegex(RuntimeError, 'not terminal'):
                parent.select_embedding_shows.function(requests, 'run')
            ti.get_task_states.return_value = {'run': {'prepare_shows_0': 'success', 'prepare_shows_1': 'failed'}}
            selected = parent.select_embedding_shows.function(requests, 'run')
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]['conf'], requests[0]['conf'])
            self.assertIsNot(selected[0]['conf'], requests[0]['conf'])
            self.assertNotEqual(selected[0]['trigger_run_id'], requests[0]['trigger_run_id'])
            ti.get_task_states.return_value = {'run': {'prepare_shows_0': 'failed', 'prepare_shows_1': 'upstream_failed'}}
            self.assertEqual(parent.select_embedding_shows.function(requests, 'run'), [])

    def test_preparation_and_embedding_have_distinct_stage_ids(self) -> None:
        """Keep phase identities distinct even when both read the same frozen run scope."""
        params = {'show': 'one', 'show_url': 'https://www.radiofrance.fr/franceculture/podcasts/one', 'database_run_id': '42'}
        prepared = preparation.prepare_pipeline.function('prepare__run__one', params)
        embedded = embedding.prepare_pipeline.function('embed__run__one', params)
        self.assertNotEqual(prepared['chunk'], embedded['chunk'])
        self.assertTrue(embedded['description_embedding'].endswith('__description_embedding'))

    def test_integration_checks_all_preparations_before_any_embedding(self) -> None:
        """Validate hosted evidence catches overlap with a second show's preparation."""
        client = MagicMock(spec=AirflowClient)
        tasks = [{'task_id': 'prepare_shows', 'state': 'success', 'start_date': '2026-12-10T10:00:00Z',
                  'end_date': '2026-12-10T10:01:00Z'},
                 {'task_id': 'prepare_shows', 'state': 'success', 'start_date': '2026-12-10T10:01:00Z',
                  'end_date': '2026-12-10T10:02:00Z'},
                 {'task_id': 'embed_shows', 'state': 'success', 'start_date': '2026-12-10T10:02:01Z',
                  'end_date': '2026-12-10T10:03:00Z'}]
        client.request.return_value = {'task_instances': tasks}
        with TemporaryDirectory() as temporary:
            evidence = Path(temporary) / 'phases.json'
            verify_phase_order(client, '/run', evidence)
            self.assertTrue(evidence.is_file())
            tasks[-1]['start_date'] = '2026-12-10T10:01:30Z'
            with self.assertRaisesRegex(RuntimeError, 'before every show preparation'):
                verify_phase_order(client, '/run', evidence)
            tasks[-1]['state'] = 'skipped'
            with self.assertRaisesRegex(RuntimeError, 'successful preparation and embedding'):
                verify_phase_order(client, '/run', evidence)
