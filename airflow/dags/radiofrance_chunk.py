"""Chunk selected database transcripts in an isolated processing container."""

from collections.abc import Mapping
import os

from docker.types import Mount

from airflow.sdk import DAG, task
from airflow.providers.docker.operators.docker import DockerOperator


with DAG(
    dag_id='radiofrance_chunk',
    description='Create and commit complete chunk sets for the selected run and show.',
    doc_md="""
## Purpose and flow
The parent pipeline supplies the database run ID and show. This DAG runs the
chunking container, which selects non-empty transcripts without any complete chunk
set and stores new sets using the run's strategy. Existing boundaries and vectors
are reused regardless of a strategy change.

## Configuration and running
Trigger `radiofrance_pipeline` with the application database and Docker network
configured in Compose. Build the chunk image and enable this DAG and its parent.
The chunk container needs database access and the pinned tokenizer in the host
Hugging Face cache (`RF_HF_HUB_CACHE`, passed by Compose). It mounts the cache
read-only and loads no weights. `RF_CHUNK_MAX_TOKENS` defaults to 512 at new-run
creation and is frozen with the tokenizer revision and document prefix in the
run strategy. The limit includes prefix and special tokens. A single oversized
segment is isolated as a singleton. The embedding task truncates its request
input to the token ceiling and logs a warning; original transcript text is retained.

## Recovery
Each chunk set and the original segments’ standalone token counts are committed
in one transaction, using the run’s frozen model configuration. A failed task leaves the current
episode incomplete while earlier committed episodes remain available. Start a
new pipeline run to continue; previously committed sets are skipped. Automatic
retries are disabled. Existing character-based sets are retained under their
original strategy; token-bounded sets use a new strategy identity.
""",
    schedule=None, catchup=False, max_active_runs=1,
    default_args={'retries': 0}, tags=['radiofrance', 'chunking'],
) as dag:
    @task
    def prepare_chunking(params: Mapping[str, object]) -> None:
        """Validate the selected show, database run ID and database credentials.

        Inputs come from the parent configuration and environment. Return no
        value and perform no database queries, file writes or network requests.
        """
        if not os.environ.get('RF_DATABASE_PASSWORD'):
            raise ValueError('RF_DATABASE_PASSWORD is required')
        run_id = str(params.get('database_run_id') or '')
        if not run_id.isdigit() or int(run_id) < 1:
            raise ValueError('A positive database_run_id is required')
        if not params.get('show'):
            raise ValueError('A selected show is required')

    ready = prepare_chunking()  # pyright: ignore[reportCallIssue]
    chunk = DockerOperator(
        task_id='chunk', image='radiofrance-chunk:dev',
        entrypoint=['python', '-m', 'chunking.database_job'],
        command=['--database-run-id', "{{ params.get('database_run_id') or '' }}",
                 '--show', "{{ params.get('show') or '' }}"],
        environment={'PGHOST': os.environ.get('RF_DATABASE_HOST', 'postgres'),
                     'PGPORT': os.environ.get('RF_DATABASE_PORT', '5432'),
                     'PGDATABASE': 'radiofrance', 'PGUSER': 'radiofrance',
                     'HF_HUB_CACHE': '/models'},
        private_environment={'PGPASSWORD': os.environ.get('RF_DATABASE_PASSWORD', '')},
        user=f"{os.environ.get('RF_UID', '1000')}:{os.environ.get('RF_GID', '1000')}",
        mounts=[Mount(source=os.environ.get('RF_HF_HUB_CACHE') or
                      os.path.expanduser('~/.cache/huggingface/hub'),
                      target='/models', type='bind', read_only=True)],
        mount_tmp_dir=False, network_mode=os.environ.get('RF_DOCKER_NETWORK', 'radiofrance_default'),
        mem_limit='1g', auto_remove='force', do_xcom_push=False,
        doc_md='Read selected transcripts from PostgreSQL and commit one complete '
               'chunk set per episode. Use the private database password; do not '
               'use intermediate filesystem artifacts or write credentials to task outputs. '
               'Read the pinned tokenizer from the read-only cache; bound every formatted '
               'chunk and final merge by the run token ceiling, preserving whole segments.',
    )
    _ = ready >> chunk
