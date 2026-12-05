"""Generate and commit run-selected transcript embeddings."""

from collections.abc import Mapping
import os
from pathlib import Path

from airflow.sdk import DAG, task
from airflow.providers.docker.operators.docker import DockerOperator
from docker.types import Mount

CACHE_HOST = os.environ.get('RF_HF_HUB_CACHE', '')

with DAG(
    dag_id='radiofrance_transcript_embedding',
    description='Generate and commit complete episode transcript embedding sets.',
    doc_md="""
## Purpose and flow
The parent pipeline supplies a database run ID and show. The embedding container
registers the vector compatibility identity, finds selected chunk sets lacking
compatible embeddings, and commits complete per-episode vector sets to PostgreSQL.
Existing vectors under compatible legacy model registrations are reused.
The run's model identity is frozen by the parent on creation. This stage reads
that identity rather than selecting or registering the run model. Description
embedding completes first, and its results remain usable if this stage fails.

## Configuration and execution
Build the embedding image and follow jobs/embedding/README.md to prepare the pinned
model cache. Set RF_HF_HUB_CACHE to its absolute host path and configure the
application database and Docker network in Compose. Trigger radiofrance_pipeline;
this DAG and its parent must be enabled. The model cache is mounted read-only.

## Recovery
No automatic retries are configured. Each complete episode is committed in one
transaction. If a task fails, start a new pipeline run: completed sets are skipped
and an interrupted episode is regenerated.
""",
    schedule=None, catchup=False, max_active_runs=1, default_args={'retries': 0},
    tags=['radiofrance', 'embedding'],
) as dag:
    @task
    def prepare_embedding(params: Mapping[str, object]) -> None:
        """Validate the selected run, show, database credentials and model cache path.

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

    ready = prepare_embedding()  # pyright: ignore[reportCallIssue]
    embed = DockerOperator(
        task_id='embed', image='radiofrance-embedding:dev',
        entrypoint=['python', '-m', 'embedding.transcript_database_job'],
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
        mount_tmp_dir=False, network_mode=os.environ.get('RF_DOCKER_NETWORK', 'radiofrance_default'),
        mem_limit='4g', auto_remove='force', do_xcom_push=False,
        doc_md='Read selected chunk text from PostgreSQL, generate normalized 256D vectors '
               'with the offline model, and commit complete episode sets atomically. '
               'The model cache is read-only and the database password is private.',
    )
    _ = ready >> embed
