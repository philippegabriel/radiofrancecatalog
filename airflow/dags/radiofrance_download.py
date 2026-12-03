"""Download selected episode metadata directly into the application database."""

import os
from collections.abc import Mapping
from pathlib import Path

from airflow.sdk import DAG, task
from airflow.providers.docker.operators.docker import DockerOperator
from docker.types import Mount

HOST = os.environ.get('RF_PROJECT_ROOT') or '/not-configured'
SELECTION = os.environ.get('RF_EPISODE_SELECTION', '')

with DAG(
    dag_id='radiofrance_download',
    description='Acquire episode metadata and commit run membership to PostgreSQL.',
    doc_md="""
## Purpose and flow
The parent pipeline supplies a database run ID and a selected show. Validate the
inputs, then acquire episode metadata in the download container. The job commits
individual episodes and run membership in PostgreSQL, oldest first. Existing
in-scope episodes are selected as well so later stages can resume incomplete work.

## Configuration and execution
Trigger `radiofrance_pipeline`; configure the application database credentials,
project path, Docker network and Radio France API secret using Compose. The
optional fixed episode fixture is mounted for integration testing. Rebuild the
download image and recreate Airflow after changing this DAG or its packages.

## Recovery
No Airflow retries are configured. If acquisition fails, start a new pipeline run.
Committed episode metadata remains available and the watermark can be safely
resumed. Subsequent stages are being migrated to the database and cannot yet
consume this stage's output; the full pipeline is temporarily in transition.
""",
    schedule=None, catchup=False, max_active_runs=1,
    default_args={'retries': 0}, tags=['radiofrance', 'download'],
) as dag:
    @task
    def prepare_download(params: Mapping[str, object]) -> None:
        """Validate the run ID, show, Docker host path and required secret settings.

        Inputs are parent DAG configuration and environment. This task returns no
        value and performs no database writes, file writes or network requests.
        """
        if not os.environ.get('RF_PROJECT_ROOT') or not Path(HOST).is_absolute():
            raise ValueError('Configure an absolute host project path')
        if not os.environ.get('RF_DATABASE_PASSWORD'):
            raise ValueError('RF_DATABASE_PASSWORD is required')
        if SELECTION and (Path(SELECTION).is_absolute() or '..' in Path(SELECTION).parts):
            raise ValueError('RF_EPISODE_SELECTION must be a project-relative path')
        if not str(params.get('database_run_id') or '').isdigit() or int(str(params['database_run_id'])) < 1:
            raise ValueError('A positive database_run_id is required')
        if not params.get('show'):
            raise ValueError('A selected show is required')

    ready = prepare_download()  # pyright: ignore[reportCallIssue]
    download = DockerOperator(
        task_id='download', image='radiofrance-download:dev',
        entrypoint=['python', '-m', 'download.episodes'],
        command=['--database-run-id', "{{ params.get('database_run_id') or '' }}",
                 '--show', "{{ params.get('show') or '' }}",
                 '--api-key-file', '/run/secrets/radiofrance-api-key',
                 *(['--episode-selection', '/input/episode-selection.json'] if SELECTION else [])],
        mounts=[Mount('/run/secrets/radiofrance-api-key', f'{HOST}/.OpenAPIKey', type='bind', read_only=True),
                *([Mount('/input/episode-selection.json', f'{HOST}/{SELECTION}', type='bind', read_only=True)] if SELECTION else [])],
        environment={'PGHOST': os.environ.get('RF_DATABASE_HOST', 'postgres'),
                     'PGPORT': os.environ.get('RF_DATABASE_PORT', '5432'),
                     'PGDATABASE': 'radiofrance', 'PGUSER': 'radiofrance'},
        private_environment={'PGPASSWORD': os.environ.get('RF_DATABASE_PASSWORD', '')},
        user=f"{os.environ.get('RF_UID', '1000')}:{os.environ.get('RF_GID', '1000')}",
        mount_tmp_dir=False, network_mode=os.environ.get('RF_DOCKER_NETWORK', 'radiofrance_default'),
        auto_remove='force', do_xcom_push=False, mem_limit='1g',
        doc_md='Fetch metadata for the selected show, atomically commit each episode and its run membership, '
               'and select existing in-scope episodes. The API key and database password remain private.',
    )
    _ = ready >> download
