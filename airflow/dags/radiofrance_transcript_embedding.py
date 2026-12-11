"""Generate and commit run-selected transcript embeddings."""

from collections.abc import Mapping
import os
import asyncio

from airflow.sdk import DAG, task
from radiofrance.libs.database.shows import registry_dsn
from radiofrance.libs.embedding_client.client import load_client_settings

with DAG(
    dag_id='radiofrance_transcript_embedding',
    description='Generate and commit complete episode transcript embedding sets.',
    doc_md="""
## Purpose and flow
The parent pipeline supplies a database run ID and show. An Airflow Python task
uses the frozen vector compatibility identity, finds selected chunk sets lacking
compatible embeddings, and commits complete per-episode vector sets to PostgreSQL.
Existing compatible vectors are reused across chunking strategies, together with
their original chunk boundaries. Missing vectors use an existing chunk set; a new
run strategy never forces completed episodes to be rechunked or re-embedded.
The run's model identity is frozen by the parent on creation. This stage reads
that identity rather than selecting or registering the run model. Description
embedding completes first, and its results remain usable if this stage fails.

## Configuration and execution
Start the published Triton CPU service using the embedding Compose profile and
rebuild/recreate Airflow. See docs/embedding-client.md. Configure the application
database and RF_EMBEDDING_ENDPOINT (default embeddingserver:8001), concurrency and
request batch size in Compose. Trigger radiofrance_pipeline; this DAG and its
parent must be enabled. Airflow reads only the pinned tokenizer from the
read-only host cache to bound oversized singleton inputs; it loads no model weights.
Truncation emits a log warning and never changes the original transcript or adds
a database record. The server validates against the frozen run identity before any inference.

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
        """Validate the selected run, show, database credentials and client settings.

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
        load_client_settings()

    ready = prepare_embedding()  # pyright: ignore[reportCallIssue]
    @task(task_id='embed', do_xcom_push=False)
    def embed_transcripts(params: Mapping[str, object]) -> None:
        """Generate selected transcript vectors through Triton and commit whole episodes.

        Read the database run ID and show from parent parameters, and database and
        transport settings from the environment. Select missing compatible sets,
        bound oversized singleton inputs with the cached tokenizer, log any truncation,
        format texts with the frozen run prefix, and infer asynchronously.
        Write each complete episode in one PostgreSQL transaction; return no XCom.
        Errors fail without retries; completed episodes remain reusable on restart.
        """
        from embedding.transcript_database_job import embed_episodes

        asyncio.run(embed_episodes(int(str(params['database_run_id'])), str(params['show']), registry_dsn()))

    embed = embed_transcripts()  # pyright: ignore[reportCallIssue]
    _ = ready >> embed
