"""Select shows, prepare all shows, embed successful preparations, then export HTML."""

from collections.abc import Mapping
import os
import math
import time
from pathlib import Path
from typing import TypedDict, cast, NotRequired

from airflow.sdk import DAG, Param, task, PokeReturnValue, get_current_context, Context, Variable
from airflow.configuration import conf as airflow_configuration
from airflow.sdk.definitions.param import ParamsDict
from airflow.providers.standard.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.providers.standard.sensors.python import PythonSensor
from psycopg2.extensions import make_dsn

from catalogue.job import export_catalogue
from radiofrance.libs.radiofrance.date_range import date_range
from radiofrance.libs.database.run_metrics import ShowMetrics, show_metrics
from run_metrics import describe_metrics, run_totals
from run_failures import failed_stage_messages

from radiofrance.libs.radiofrance.shows import ShowSelection
from radiofrance.libs.database.shows import read_show_choices, registry_dsn
from radiofrance.libs.database.runs import create_or_get_run


class UnboundedMonitorSensor(PythonSensor):
    """Reschedule until the parent finishes, with no elapsed-time deadline.

    Airflow requires a finite sensor timeout during construction/serialization.
    Disable that deadline only in the worker before the standard sensor loop;
    no nonfinite number is stored in the serialized DAG. Failures and cancellation
    still propagate normally, and each unsuccessful check releases the worker.
    """

    def execute(self, context: Context) -> object:
        """Run the normal Python sensor with an unlimited elapsed-time allowance."""
        self.timeout = math.inf
        return super().execute(context)


class ShowConf(TypedDict):
    from_date: NotRequired[str]
    to_date: NotRequired[str]
    show: str
    show_url: str
    database_run_id: int


class ShowRequest(TypedDict):
    trigger_run_id: str
    conf: ShowConf


SHOW_CHOICES = read_show_choices()


with DAG(
    dag_id='radiofrance_pipeline',
    description='Select shows, prepare episodes for all shows, generate embeddings, then refresh HTML.',
    doc_md="""
## Trigger form
Select one or more slugs in shows (an array of strings), choose all_enabled, or
provide new_show_url (an array of HTTPS Radio France programme URLs).
Optional from_date/to_date (YYYY-MM-DD) select inclusive Europe/Paris broadcast
dates for every show. With either bound supplied, ignore the latest database
watermark and skip all already committed episode IDs, allowing historical backfills.
Leave both dates blank for normal incremental acquisition. Reversed/invalid ranges
fail before show registration. Bounds are included in the unified monitor log.
The selection is their union. At least one option is required. The initial task
validates URLs and registers missing shows transactionally in shows,
then records a processing run and freezes the exact selection in the application database and XCom.
The embedding model configuration is loaded from RF_EMBEDDING_CONFIG and
registered in embedding_model in the same transaction as the run. Subsequent
stages read this frozen identity; config changes apply only to new runs.
A retried selection task reuses the stored run and show selection. A short read-only registry query populates
the multi-select suggestions during parsing; failures leave the DAG available.
Suggestions are refreshed on the next parse and runtime selection is revalidated.

## Flow and configuration
The download, transcript, chunk and embedding stages commit to PostgreSQL.
select_shows queues one prepare_episodes run per selected show. After all
preparations finish, select_embedding_shows queues embed_episodes only for shows
whose preparation succeeded. Each coordinator has max_active_runs=1, serializing
shows within its phase. No embeddings begin until every preparation is terminal.
Enable both coordinators, the five stage DAGs and this parent. Apply
the upgrades in services/database/CATALOGUE_NAMES_MIGRATION.md to existing databases and rebuild
the affected images. Fresh databases create the registry before episodes.
Compose provides application DB credentials, Docker settings and the Triton
endpoint. Keep the selected inference service available throughout the run;
neither the coordinator nor the monitoring task manages its lifecycle.

## Outputs and recovery
PostgreSQL stores run scope, completed transcripts, chunk sets and embeddings.
The parent generates the HTML catalogue under data/catalogue after processing.
Processing and monitoring have no elapsed-time deadline; manual cancellation remains available.
Successful shows commit independently; a failed show leaves those commits intact
and does not prevent successfully prepared shows from running embeddings. The parent fails
if any show fails. Both embedding stages commit each episode directly to the database. Date bounds
apply through download selection. monitor_run reports both embedding stages.
Description embedding runs after chunking and before transcript embedding so
interrupted transcript work leaves complete description search results available.
catalogue runs once only if all selected shows succeed, using
all committed episodes. A new parent run reuses compatible committed results and database cutoffs.
Registered URLs persist even if acquisition later fails. URL syntax is validated
before registration; the live API determines whether a programme actually exists.
Automatic retries and child resets are disabled. See docs/storage.md.

## Unified live progress
Open monitor_run > Logs in this parent run for all selected shows. It polls
committed database counts every ten seconds, rescheduling
between polls so it does not hold a worker slot. Short, separate lines distinguish
all five stages in a table: In scope, Existing, Processed and Remaining.
Transcript counts include completed empty checks. Missing chunk sets are estimated
from transcript characters (approximately three characters per token for the
frozen token ceiling) and marked (estimated) until exact counts exist.
Unknown database state or model compatibility is shown as Checking…;
duration means estimated time remaining, or Calculating… until a rate is measured.
If only one embedding stage has a measured rate, show its estimate and explicitly
mark the other pending stage as untimed rather than suppressing the estimate.
Remaining counts cover currently available chunks. Observed
embedding commit throughput is measured between monitor samples; it includes
processing and database time, and only changes when an episode is committed.
The completion XCom contains per-show metrics and terminal processing states,
including failed or skipped work. Failed stages include their underlying exception
(episode/segment and token counts when relevant), read from the shared local
Airflow logs. If logs are unavailable, the monitor names the failed child run
and explicitly reports that details are unavailable. The monitor observes but does not hide failures.

""",
    params=ParamsDict({
        'from_date': Param(None, type=['null', 'string'], format='date', title='From date',
            description='Optional inclusive broadcast date, Europe/Paris. Explicit dates bypass the latest database cutoff.'),
        'to_date': Param(None, type=['null', 'string'], format='date', title='To date',
            description='Optional inclusive broadcast date, Europe/Paris. Leave both dates blank for incremental processing.'),
        'shows': Param([], type='array', items={'type': 'string'}, examples=SHOW_CHOICES,
            title='Shows',
            description='Select one or more registered shows. Choices refresh when Airflow reloads this DAG.'),
        'all_enabled': Param(False, type='boolean', description='Process all enabled shows in the registry.'),
        'new_show_url': Param([], type='array', items={'type': 'string'}, title='New show URLs',
            description='Register and process new shows: https://www.radiofrance.fr/<station>/podcasts/<show>'),
    }),
    schedule=None, catchup=False, max_active_runs=1,
    default_args={'retries': 0}, tags=['radiofrance', 'pipeline'],
) as dag:
    @task(multiple_outputs=False)
    def select_shows(params: Mapping[str, object], run_id: str) -> list[ShowRequest]:
        """Validate trigger options, register new shows, and return frozen child requests.

        Inputs are the show selection, optional inclusive Paris dates and parent
        run ID. Atomically writes the application show registry, processing run and frozen show selection.
        Returns public slugs, URLs and explicit child IDs; no credentials or model
        data enter XCom. Empty/unknown selections fail before downloads start.
        """
        bounds = date_range(cast(str | None, params.get('from_date')), cast(str | None, params.get('to_date')))
        password = os.environ.get('RF_DATABASE_PASSWORD', '')
        if not password:
            raise ValueError('Configure RF_DATABASE_PASSWORD in Compose')
        dsn = make_dsn(host=os.environ.get('RF_DATABASE_HOST', 'postgres'),
            port=os.environ.get('RF_DATABASE_PORT', '5432'), dbname='radiofrance',
            user='radiofrance', password=password)
        if dsn is None:
            raise ValueError('Could not construct application database connection')
        selection: ShowSelection = {'shows': cast(list[str], params['shows']),
            'all_enabled': cast(bool, params['all_enabled']),
            'new_show_url': cast(list[str], params['new_show_url'])}
        processing_run = create_or_get_run(dsn, run_id, selection, bounds['from_date'], bounds['to_date'])
        programmes = processing_run['shows']
        print(f"Processing run: {processing_run['id']}")
        print('Selected shows: ' + ', '.join(item['slug'] for item in programmes))
        requests: list[ShowRequest] = []
        for programme in programmes:
            conf: ShowConf = {'show': programme['slug'], 'show_url': programme['url'], 'database_run_id': processing_run['id']}
            if bounds['from_date']:
                conf['from_date'] = bounds['from_date']
            if bounds['to_date']:
                conf['to_date'] = bounds['to_date']
            requests.append({'trigger_run_id': f"prepare__{run_id}__{programme['slug']}", 'conf': conf})
        return requests

    requests = select_shows()  # pyright: ignore[reportCallIssue]
    preparations = TriggerDagRunOperator.partial(
        task_id='prepare_shows', trigger_dag_id='prepare_episodes',
        wait_for_completion=True, deferrable=True, fail_when_dag_is_paused=True,
        reset_dag_run=False, skip_when_already_exists=False,
        allowed_states=['success'], failed_states=['failed'], poke_interval=15,
        doc_md='Queue one serialized preparation coordinator per show. Wait for metadata, '
            'transcripts and chunking to commit; propagate preparation failures.',
    ).expand_kwargs(requests)

    @task(multiple_outputs=False, trigger_rule='all_done')
    def select_embedding_shows(requests: list[ShowRequest], run_id: str) -> list[ShowRequest]:
        """After every preparation ends, select successful shows for embedding.

        Read mapped preparation states through the Airflow SDK. Return a new
        list of explicit embedding coordinator IDs with the same frozen show,
        dates and database run ID. Failed preparations stay failed in the parent
        while successful shows can finish. No files, database data or servers
        are changed; the list is empty when every preparation failed.
        """
        ti = get_current_context().get('ti')
        if ti is None:
            raise RuntimeError('Airflow task context is required')
        states = ti.get_task_states(dag_id='radiofrance_pipeline', run_ids=[run_id],
                                   task_ids=['prepare_shows']).get(run_id, {})
        selected: list[ShowRequest] = []
        for index, request in enumerate(requests):
            state = states.get(f'prepare_shows_{index}')
            if state not in {'success', 'failed', 'upstream_failed', 'skipped', 'removed'}:
                raise RuntimeError(f'Preparation state is not terminal for {request["conf"]["show"]}: {state}')
            if state == 'success':
                selected.append({'trigger_run_id': 'embed__' + request['trigger_run_id'].removeprefix('prepare__'),
                                 'conf': request['conf'].copy()})
            else:
                print(f'Skipping embeddings for {request["conf"]["show"]}: preparation {state}', flush=True)
        return selected

    embedding_requests = select_embedding_shows(requests)  # pyright: ignore[reportCallIssue]
    _ = preparations >> embedding_requests
    embeddings = TriggerDagRunOperator.partial(
        task_id='embed_shows', trigger_dag_id='embed_episodes',
        wait_for_completion=True, deferrable=True, fail_when_dag_is_paused=True,
        reset_dag_run=False, skip_when_already_exists=False,
        allowed_states=['success'], failed_states=['failed'], poke_interval=15,
        doc_md='After the preparation barrier, queue one embedding coordinator per successfully '
            'prepared show. Descriptions precede transcripts; both use the existing Triton endpoint.',
    ).expand_kwargs(embedding_requests)

    @task
    def catalogue() -> None:
        """Export committed episodes from PostgreSQL to the mounted HTML catalogue.

        Runs after all selected shows succeed. Uses the application database
        credentials from Airflow's environment, writes the catalogue directory,
        and replaces its manifest last. A failure leaves database results intact.
        """
        result = export_catalogue(Path('/opt/radiofrance/catalogue'), dsn=registry_dsn(), replace=True)
        print(f"Catalogue generated: {result['episode_count']} episodes across {len(result['shows'])} shows", flush=True)

    catalogue_task = catalogue()

    def monitor_run(requests: list[ShowRequest], run_id: str) -> PokeReturnValue:
        """Publish one live log for selected shows while child DAGs and catalogue run.

        Read committed counts from the application database and task states through
        Airflow's SDK. Compute observed commit throughput from successive samples. Persist the last printed messages and sampling state in a temporary Airflow
        Variable across reschedules, logging the selected shows first and then only changes.
        Use a table of In scope, Existing, Processed and Remaining for all stages.
        Read the child download task state to avoid claiming a zero episode scope
        before selection completes. Estimate unchunked transcript counts from
        character lengths and explicitly label estimates. Show Checking… before
        model registration and estimate remaining duration from
        persisted transcript and description processing rates independently.
        Publish partial duration estimates with untimed stages labelled explicitly.
        Log the configured Triton endpoint and request scheduling; these runtime
        settings are separate from the frozen database model identity. Do not
        poll, start, stop or manage the inference service here.
        Delete the Variable after terminal completion. A cancelled run may leave one behind. Return final per-show metrics
        and terminal states in XCom; failed stages remain failures in the parent.
        Monitoring has no elapsed-time deadline; cancellation still stops it.
        Failed child tasks are summarized from the shared local Airflow logs, including
        the original container exception rather than only the trigger failure.
        No model loading or artifact writes occur here.
        """
        ti = get_current_context().get('ti')
        if ti is None:
            raise RuntimeError('Airflow task context is required')
        if not requests:
            raise ValueError('Monitor requires a selected show and database run')
        variable_key = f"radiofrance_monitor_{requests[0]['conf']['database_run_id']}"
        saved = cast(dict[str, object], Variable.get(variable_key, default={}, deserialize_json=True))
        previous = cast(dict[str, str], saved.get('messages', {}))
        metrics: dict[str, ShowMetrics] = {}
        samples = cast(dict[str, dict[str, float]], saved.get('samples', {}))
        now = time.time()
        next_samples: dict[str, dict[str, float]] = {}
        messages: dict[str, str] = {'selection': f'Selected shows ({len(requests)}):\n'
            + '\n'.join('  ' + request['conf']['show'] for request in requests)}
        from radiofrance.libs.embedding_client.client import load_client_settings

        embedding = load_client_settings()
        messages['embedding_service'] = (f'Embedding server (Triton gRPC): {embedding.endpoint}\n'
            f'  Concurrent requests: {embedding.concurrency}   Texts per request: {embedding.request_batch_size}\n'
            '  Rates below measure committed database results, including inference and write time.')
        if requests:
            conf = requests[0]['conf']
            messages['date_range'] = ('Date range (Europe/Paris): '
                + f"{conf.get('from_date') or 'unbounded'} to {conf.get('to_date') or 'unbounded'}"
                if conf.get('from_date') or conf.get('to_date') else 'Date selection: incremental database cutoff')
        def read_states(dag_id: str, child_run: str) -> dict[str, str | None]:
            """Read all states for an explicit child run through the task SDK."""
            return cast(dict[str, str | None], ti.get_task_states(
                dag_id=dag_id, run_ids=[child_run]).get(child_run, {}))

        log_root = Path(airflow_configuration.get('logging', 'base_log_folder'))
        for request in requests:
            show = request['conf']['show']
            metrics[show] = show_metrics(registry_dsn(), request['conf']['database_run_id'], show)
            child_run = request['trigger_run_id']
            child_states = read_states('prepare_episodes', child_run)
            metrics[show]['selection_complete'] = child_states.get('download') == 'success'
            for stage, failure in failed_stage_messages('prepare_episodes', child_run, child_states, read_states, log_root).items():
                messages[f'failure:{show}:prepare:{stage}'] = f'[{show}]\n{failure}'
            prior = samples.get(show)
            rate = prior.get('rate') if prior else None
            description_rate = prior.get('description_rate') if prior else None
            if prior and now > prior['time'] and metrics[show]['generated'] > prior['generated']:
                rate = (metrics[show]['generated'] - prior['generated']) / (now - prior['time'])
            description_time = prior.get('description_time', now) if prior else now
            description_generated = prior.get('description_generated', 0.0) if prior else 0.0
            if prior and now > description_time and metrics[show]['descriptions_generated'] > description_generated:
                description_rate = (metrics[show]['descriptions_generated'] - description_generated) / (now - description_time)
            # Keep the prior timestamp while an episode is still being encoded:
            # its vectors become visible together only when the episode commits.
            next_samples[show] = dict(prior) if prior else {}
            if not prior or metrics[show]['generated'] != prior['generated']:
                next_samples[show].update(time=now, generated=float(metrics[show]['generated']))
            if not prior or metrics[show]['descriptions_generated'] != description_generated:
                next_samples[show].update(description_time=now,
                    description_generated=float(metrics[show]['descriptions_generated']))
            if rate is not None:
                next_samples[show]['rate'] = rate
            if description_rate is not None:
                next_samples[show]['description_rate'] = description_rate
            messages[show] = describe_metrics(show, metrics[show], rate, description_rate)
        all_states = ti.get_task_states(dag_id='radiofrance_pipeline', run_ids=[run_id],
            task_ids=['prepare_shows', 'select_embedding_shows', 'embed_shows', 'catalogue'])
        states = cast(dict[str, str | None], all_states.get(run_id, {}))
        if any(state == 'failed' for key, state in states.items() if key.startswith('embed_shows')):
            for request in requests:
                show = request['conf']['show']
                child_run = 'embed__' + request['trigger_run_id'].removeprefix('prepare__')
                for stage, failure in failed_stage_messages('embed_episodes', child_run,
                        read_states('embed_episodes', child_run), read_states, log_root).items():
                    messages[f'failure:{show}:embed:{stage}'] = f'[{show}]\n{failure}'
        messages['states'] = 'Processing states:\n' + '\n'.join(
            f'  {task}: {state or "pending"}' for task, state in sorted(states.items()))
        for key, message in messages.items():
            if previous.get(key) != message:
                print(message, flush=True)
        Variable.set(variable_key, {'messages': messages, 'samples': next_samples}, serialize_json=True)
        terminal = {'success', 'failed', 'upstream_failed', 'skipped', 'removed'}
        expected = ['catalogue', 'select_embedding_shows', *(f'prepare_shows_{index}' for index in range(len(requests)))]
        embedding_states = [state for key, state in states.items()
                            if key == 'embed_shows' or key.startswith('embed_shows_')]
        done = (all(states.get(key) in terminal for key in expected)
                and bool(embedding_states) and all(state in terminal for state in embedding_states))
        if done:
            Variable.delete(variable_key)
            print('Run complete. Final metrics (unreported stages remain unknown):', flush=True)
            for show, values in metrics.items():
                print(describe_metrics(show, values), flush=True)
            print(describe_metrics('Run totals', run_totals(metrics)), flush=True)
            print('Final ' + messages['states'].lower(), flush=True)
        return PokeReturnValue(is_done=done, xcom_value={'shows': metrics, 'totals': run_totals(metrics), 'states': states,
            'failures': {key: value for key, value in messages.items() if key.startswith('failure:')}} if done else None)

    monitoring = UnboundedMonitorSensor(
        task_id='monitor_run', python_callable=monitor_run,
        op_kwargs={'requests': requests, 'run_id': '{{ run_id }}'},
        poke_interval=10, mode='reschedule',
        doc_md='Publish unified per-show metrics every ten seconds until processing and catalogue tasks finish. '
            'Reschedule between checks without an elapsed-time deadline. Read committed database counts and task states; '
            'persist sample state in a temporary Airflow Variable until completion. Summarize original child-task exceptions '
            'from shared local logs, with an explicit fallback if unavailable. Failures remain failures and cancellation stops monitoring.',
    )
    _ = [preparations, embeddings] >> catalogue_task
