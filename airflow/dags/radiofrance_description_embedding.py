"""Generate and commit run-selected episode description embeddings."""

from collections.abc import Mapping
import os
import asyncio

from airflow.sdk import DAG, task
from radiofrance.libs.database.shows import registry_dsn
from radiofrance.libs.embedding_client.client import load_client_settings

with DAG(
    dag_id='radiofrance_description_embedding',
    description='Generate and commit episode description embeddings for a processing run.',
    doc_md="""
## Purpose and flow
The parent supplies a database run ID and show. The Airflow task selects
nonblank descriptions needing vectors, formats title and description using the
model's document template and commits each vector with its source text.
Compatible existing vectors with matching source text are reused.
Runs after chunking and before transcript embedding. The base model is already
frozen in the database when the parent run is created; this stage does not depend
on transcript embedding having executed. The Triton connection is opened only when missing descriptions exist.
Inference uses bounded asynchronous requests; Airflow loads no model weights.

## Configuration and execution
Start the published Triton CPU service with `docker compose --profile embedding
up -d --wait embeddingserver`, rebuild/recreate Airflow, and trigger
`radiofrance_pipeline`. See docs/embedding-client.md. Configure database
credentials and RF_EMBEDDING_ENDPOINT (default embeddingserver:8001), concurrency
and request batch size in Compose. Enable this DAG and its parent. No host model
cache is required by this task; the server manages its own cache.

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

    ready = prepare_descriptions()  # pyright: ignore[reportCallIssue]
    @task(task_id='embed', do_xcom_push=False)
    def embed_descriptions(params: Mapping[str, object]) -> None:
        """Encode missing selected descriptions through Triton and commit each vector.

        Read the database run ID and show from parent parameters, and database and
        client settings from the environment. Query PostgreSQL for pending work,
        validate the server against the frozen run identity and publish completed
        vectors with their source text. Return no XCom. Errors fail the task
        without retries; earlier committed pages remain reusable on manual restart.
        """
        from embedding.description_database_job import embed_descriptions as generate

        asyncio.run(generate(int(str(params['database_run_id'])), str(params['show']), registry_dsn()))

    embed = embed_descriptions()  # pyright: ignore[reportCallIssue]
    _ = ready >> embed
