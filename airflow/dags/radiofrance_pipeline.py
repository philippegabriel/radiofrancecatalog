"""Resolve registered/new shows at trigger time, process them serially, then export HTML."""

from collections.abc import Mapping
import os
import math
import time
from typing import TypedDict, cast, NotRequired

from airflow.sdk import DAG, Param, task, PokeReturnValue, get_current_context, Context, Variable
from airflow.sdk.definitions.param import ParamsDict
from airflow.providers.standard.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.providers.docker.operators.docker import DockerOperator
from airflow.providers.standard.sensors.python import PythonSensor
from docker.types import Mount
from psycopg2.extensions import make_dsn

from radiofrance.libs.radiofrance.date_range import date_range
from radiofrance.libs.database.run_metrics import ShowMetrics, show_metrics
from run_metrics import describe_metrics, run_totals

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
    description='Select registered shows or add programme URLs, process each show, then refresh HTML.',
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
A retried selection task reuses the stored run and show selection. A short read-only registry query populates
the multi-select suggestions during parsing; failures leave the DAG available.
Suggestions are refreshed on the next parse and runtime selection is revalidated.

## Flow and configuration
The download, transcript, chunk and embedding stages commit to PostgreSQL.
select_shows queues one process_episodes run per selected show.
That coordinator has max_active_runs=1, so only one show's processing chain can
be active at once. Enable it, the six stage DAGs and this parent. Apply
 the upgrades in services/database/CATALOGUE_NAMES_MIGRATION.md to existing databases and rebuild
the affected images. Fresh databases create the registry before episodes.
Compose provides application DB credentials and Docker/model settings.

## Outputs and recovery
Each show has data/runs/<UTC timestamp>/<show>/download metadata and explicit shared
corpus references. All stage records use data/runs/<timestamp>/<show>/<stage>.
Processing and monitoring have no elapsed-time deadline; manual cancellation remains available.
Successful shows commit independently; a failed show leaves those commits intact
and does not prevent other already queued shows from running. The parent fails
if any show fails. Both embedding stages commit each episode directly to the database. Date bounds
apply through download selection. monitor_run reports both embedding stages.
catalogue runs once only if all selected shows succeed, using
all committed episodes. A new parent run reuses files and database cutoffs.
Registered URLs persist even if acquisition later fails. URL syntax is validated
before registration; the live API determines whether a programme actually exists.
Automatic retries and child resets are disabled. See docs/storage.md.

## Unified live progress
Open monitor_run > Logs in this parent run for all selected shows. It polls
committed database counts every ten seconds, rescheduling
between polls so it does not hold a worker slot. Counts include reused results as well as newly generated embeddings. Observed
embedding commit throughput is measured between monitor samples; it includes
processing and database time, and only changes when an episode is committed.
The completion XCom contains per-show metrics and terminal processing states,
including failed or skipped work. The monitor observes but does not hide failures.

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
            requests.append({'trigger_run_id': f"shows__{run_id}__{programme['slug']}", 'conf': conf})
        return requests

    requests = select_shows()  # pyright: ignore[reportCallIssue]
    shows = TriggerDagRunOperator.partial(
        task_id='process_shows', trigger_dag_id='process_episodes',
        wait_for_completion=True, deferrable=True, fail_when_dag_is_paused=True,
        reset_dag_run=False, skip_when_already_exists=False,
        allowed_states=['success'], failed_states=['failed'], poke_interval=15,
        doc_md='Queue one explicit single-show coordinator per frozen registry selection. '
            'The coordinator max_active_runs=1 serializes full show chains. Defer while waiting; '
            'any failure fails the parent, and catalogue runs only after all successes.',
    ).expand_kwargs(requests)
    catalogue = DockerOperator(
        task_id='catalogue', image='radiofrance-database:dev',
        entrypoint=['python', '-m', 'database_loader.catalogue'],
        command=['--output-dir', '/data/catalogue', '--replace'],
        docker_url='unix://var/run/docker.sock', api_version='auto',
        mounts=[Mount('/data', f'{os.environ.get("RF_PROJECT_ROOT") or "/not-configured"}/data', type='bind')],
        environment={'PGHOST': os.environ.get('RF_DATABASE_HOST', 'postgres'),
            'PGPORT': os.environ.get('RF_DATABASE_PORT', '5432'),
            'PGDATABASE': 'radiofrance', 'PGUSER': 'radiofrance'},
        private_environment={'PGPASSWORD': os.environ.get('RF_DATABASE_PASSWORD', '')},
        user=f"{os.environ.get('RF_UID', '1000')}:{os.environ.get('RF_GID', '1000')}",
        network_mode=os.environ.get('RF_DOCKER_NETWORK', 'radiofrance_default'),
        mount_tmp_dir=False, auto_remove='force', do_xcom_push=False, mem_limit='1g',
        doc_md='After all show stages succeed, read committed episode metadata in a read-only snapshot. '
            'Refresh the shared static HTML catalogue and count manifest under data/catalogue, '
            'using the host UID/GID. No database writes, model inference or web publication. '
            'A failure leaves the committed database results intact; a fresh pipeline run can regenerate the site.',
    )
    def monitor_run(requests: list[ShowRequest], run_id: str) -> PokeReturnValue:
        """Publish one live log for selected shows while child DAGs and catalogue run.

        Read committed counts from the application database and task states through
        Airflow's SDK. Compute observed commit throughput from successive samples. Persist the last printed messages and sampling state in a temporary Airflow
        Variable across reschedules, logging the selected shows first and then only changes.
        Delete the Variable after terminal completion. A cancelled run may leave one behind. Return final per-show metrics
        and terminal states in XCom; failed stages remain failures in the parent.
        Monitoring has no elapsed-time deadline; cancellation still stops it.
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
        messages: dict[str, str] = {'selection': f'Selected shows ({len(requests)}): '
            + ', '.join(request['conf']['show'] for request in requests)}
        if requests:
            conf = requests[0]['conf']
            messages['date_range'] = ('Date range (Europe/Paris): '
                + f"{conf.get('from_date') or 'unbounded'} to {conf.get('to_date') or 'unbounded'}"
                if conf.get('from_date') or conf.get('to_date') else 'Date selection: incremental database cutoff')
        for request in requests:
            show = request['conf']['show']
            metrics[show] = show_metrics(registry_dsn(), request['conf']['database_run_id'], show)
            prior = samples.get(show)
            rate = None
            if prior and now > prior['time'] and metrics[show]['generated'] > prior['generated']:
                rate = (metrics[show]['generated'] - prior['generated']) / (now - prior['time'])
            # Keep the prior timestamp while an episode is still being encoded:
            # its vectors become visible together only when the episode commits.
            next_samples[show] = (prior if prior and metrics[show]['generated'] == prior['generated']
                else {'time': now, 'generated': float(metrics[show]['generated'])})
            messages[show] = describe_metrics(show, metrics[show], rate)
        all_states = ti.get_task_states(dag_id='radiofrance_pipeline', run_ids=[run_id],
            task_ids=['process_shows', 'catalogue'])
        states = cast(dict[str, str | None], all_states.get(run_id, {}))
        messages['states'] = 'Processing states: ' + str(states)
        for key, message in messages.items():
            if previous.get(key) != message:
                print(message, flush=True)
        Variable.set(variable_key, {'messages': messages, 'samples': next_samples}, serialize_json=True)
        terminal = {'success', 'failed', 'upstream_failed', 'skipped', 'removed'}
        expected = ['catalogue', *(f'process_shows_{index}' for index in range(len(requests)))]
        done = all(states.get(key) in terminal for key in expected)
        if done:
            Variable.delete(variable_key)
            print('Run complete. Final metrics (unreported stages remain unknown):', flush=True)
            for show, values in metrics.items():
                print(describe_metrics(show, values), flush=True)
            print('Run totals: ' + str(run_totals(metrics)), flush=True)
            print('Final processing states: ' + str(states), flush=True)
        return PokeReturnValue(is_done=done, xcom_value={'shows': metrics, 'totals': run_totals(metrics), 'states': states} if done else None)

    monitoring = UnboundedMonitorSensor(
        task_id='monitor_run', python_callable=monitor_run,
        op_kwargs={'requests': requests, 'run_id': '{{ run_id }}'},
        poke_interval=10, mode='reschedule',
        doc_md='Publish unified per-show metrics every ten seconds until processing and catalogue tasks finish. '
            'Reschedule between checks without an elapsed-time deadline. Read committed database counts and task states; '
            'persist sample state in a temporary Airflow Variable until completion. Failures remain failures and cancellation stops monitoring.',
    )
    _ = shows >> catalogue
