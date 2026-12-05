"""Generate and commit run-selected episode description embeddings."""

from collections.abc import Mapping
import os
from pathlib import Path

from airflow.sdk import DAG, task
from airflow.providers.docker.operators.docker import DockerOperator
from docker.types import Mount

CACHE_HOST = os.environ.get('RF_HF_HUB_CACHE', '')

with DAG(
    dag_id='radiofrance_description_embedding',
    description='Generate and commit episode description embeddings for a processing run.',
    doc_md="""
## Purpose and flow
The parent supplies a database run ID and show. The embedding container selects
nonblank descriptions needing vectors, formats title and description using the
model's document template and commits each vector with its source text.
Compatible existing vectors with matching source text are reused.
Runs after chunking and before transcript embedding. The base model is already
frozen in the database when the parent run is created; this stage does not depend
on transcript embedding having executed. The model is loaded only when needed.

## Configuration and execution
Trigger `radiofrance_pipeline`; build the embedding image and prepare the pinned
model cache as described in jobs/embedding/README.md. Set RF_HF_HUB_CACHE to an
absolute host path and configure database credentials and Docker network in
Compose. Enable this DAG and its parent. The model cache is mounted read-only.

## Recovery
Each vector is committed independently after verifying the episode text has not
changed. A failed task leaves earlier vectors committed; start a new pipeline run
to continue. Automatic retries are disabled.
""",
    schedule=None, catchup=False, max_active_runs=1, default_args={'retries': 0},
    tags=['radiofrance', 'embedding'],
) as dag:
    @task
    def prepare_descriptions(params: Mapping[str, object]) -> None:
        """Validate the selected run, show, database credentials and model cache.

        Inputs come from parent configuration and environment. Return no value;
        perform no database queries, model loading, file writes or network calls.
        """
        if not os.environ.get('RF_DATABASE_PASSWORD'):
            raise ValueError('RF_DATABASE_PASSWORD is required')
        run_id = str(params.get('database_run_id') or '')
        if not run_id.isdigit() or int(run_id) < 1:
            raise ValueError('A positive database_run_id is required')
        if not params.get('show'):
            raise ValueError('A selected show is required')
        if not CACHE_HOST or not Path(CACHE_HOST).is_absolute():
            raise ValueError('Set RF_HF_HUB_CACHE to an absolute host model cache path')

    ready = prepare_descriptions()  # pyright: ignore[reportCallIssue]
    embed = DockerOperator(
        task_id='embed', image='radiofrance-embedding:dev',
        entrypoint=['python', '-m', 'embedding.description_database_job'],
        command=['--database-run-id', "{{ params.get('database_run_id') or '' }}",
                 '--show', "{{ params.get('show') or '' }}"],
        mounts=[Mount('/home/embedding/.cache/huggingface/hub', CACHE_HOST or '/not-configured-hf-cache',
                      type='bind', read_only=True)],
        environment={'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1',
                     'PGHOST': os.environ.get('RF_DATABASE_HOST', 'postgres'),
                     'PGPORT': os.environ.get('RF_DATABASE_PORT', '5432'),
                     'PGDATABASE': 'radiofrance', 'PGUSER': 'radiofrance'},
        private_environment={'PGPASSWORD': os.environ.get('RF_DATABASE_PASSWORD', '')},
        user=f"{os.environ.get('RF_UID', '1000')}:{os.environ.get('RF_GID', '1000')}",
        network_mode=os.environ.get('RF_DOCKER_NETWORK', 'radiofrance_default'),
        mount_tmp_dir=False, auto_remove='force', do_xcom_push=False, mem_limit='4g',
        doc_md='Read selected episode descriptions from PostgreSQL, encode normalized '
               '256D vectors using the offline model, and commit each vector and '
               'its source text. The database password is private.',
    )
    _ = ready >> embed
