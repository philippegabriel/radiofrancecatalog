"""Fetch run-selected episode transcripts into PostgreSQL."""

import os
from collections.abc import Mapping

from airflow.sdk import DAG, task
from airflow.providers.docker.operators.docker import DockerOperator


with DAG(
    dag_id='radiofrance_transcript',
    description='Acquire selected episode transcripts and commit each successful check.',
    doc_md="""
## Purpose and flow
The parent pipeline supplies a database run ID and selected show. This stage runs
in the download image, finds selected episodes without a completed transcript
check, and commits each transcript and its segments atomically to PostgreSQL.

## Configuration and running
Trigger `radiofrance_pipeline`; configure application database credentials and
the Docker network in Compose. Build the download image and enable this DAG and
its parent. Radio France transcript requests use the public transcript endpoint.

## Recovery
A 404 or successful empty response is stored as an empty checked transcript;
existing nonempty transcripts are immutable. Empty successful checks are not
automatically repeated. Network, HTTP and malformed response errors fail the
task without recording a successful check. Start a new pipeline run after failure;
completed checks are reused. Downstream stages remain in transition.
""",
    schedule=None, catchup=False, max_active_runs=1,
    default_args={'retries': 0}, tags=['radiofrance', 'transcript'],
) as dag:
    @task
    def prepare_transcript(params: Mapping[str, object]) -> None:
        """Validate the selected show, database run ID and database credentials.

        Inputs are the parent configuration and environment. Return no value and
        perform no file writes, database queries or network requests.
        """
        if not os.environ.get('RF_DATABASE_PASSWORD'):
            raise ValueError('RF_DATABASE_PASSWORD is required')
        run_id = str(params.get('database_run_id') or '')
        if not run_id.isdigit() or int(run_id) < 1:
            raise ValueError('A positive database_run_id is required')
        if not params.get('show'):
            raise ValueError('A selected show is required')

    ready = prepare_transcript()  # pyright: ignore[reportCallIssue]
    acquire = DockerOperator(
        task_id='download_transcripts', image='radiofrance-download:dev',
        entrypoint=['python', '-m', 'download.transcripts'],
        command=['--database-run-id', "{{ params.get('database_run_id') or '' }}",
                 '--show', "{{ params.get('show') or '' }}"],
        environment={'PGHOST': os.environ.get('RF_DATABASE_HOST', 'postgres'),
                     'PGPORT': os.environ.get('RF_DATABASE_PORT', '5432'),
                     'PGDATABASE': 'radiofrance', 'PGUSER': 'radiofrance'},
        private_environment={'PGPASSWORD': os.environ.get('RF_DATABASE_PASSWORD', '')},
        user=f"{os.environ.get('RF_UID', '1000')}:{os.environ.get('RF_GID', '1000')}",
        mount_tmp_dir=False, network_mode=os.environ.get('RF_DOCKER_NETWORK', 'radiofrance_default'),
        auto_remove='force', do_xcom_push=False, mem_limit='1g',
        doc_md='Fetch only unchecked episodes selected for this run and show. Commit each successful '
               'transcript check and its complete segment list in one database transaction. '
               'Use the private database password; HTTP failures fail the task.',
    )
    _ = ready >> acquire
