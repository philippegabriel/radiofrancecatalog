# Episode download migration

The Airflow download DAG now calls `python -m download.episodes` with a database
run ID and show. It commits metadata and run membership to PostgreSQL, one
transaction per episode. It reads the API secret from a runtime-mounted file and
the database connection from standard libpq environment variables. The subsequent transcript, chunking and embedding stages also commit
their results directly to the database.

To recover from failure, start a new pipeline run. Episode metadata is fetched
before publication and committed oldest first, so a restart can safely use the
committed watermark, including episodes sharing its second. Explicit date runs
include all existing episodes within their bounds. When the run has no model ID,
incremental runs conservatively select all existing episodes of the show as
well; later stages determine which work is needed.

## Running through Airflow

Follow [Airflow deployment](../../airflow/DEPLOYMENT.md) to build the images and
trigger `radiofrance_pipeline`. The download worker connects to PostgreSQL on
`RF_DOCKER_NETWORK`; its API-key file is mounted read-only from `.OpenAPIKey`.

The database watermark supports incremental acquisition by publication timestamp,
including episodes sharing its cutoff second. It is not reconciliation of
backdated episodes. Explicit date ranges select existing episodes within their
bounds as well as newly acquired ones. Fixed integration samples select the IDs
from the committed fixture.

The old file-based `download.job` remains available for legacy tools, but is not
used by the current Airflow pipeline.

## Validation

```bash
uv run --locked --group test pyright
bash ci/run-tests
```

## Transcript stage

The separate `radiofrance_transcript` DAG invokes `python -m download.transcripts`
in the same download image. It receives the database run ID and show, reads the
selected episodes in bounded pages, and commits each complete check and its
segments together. A 404 or a successful empty response becomes an empty
transcript with `checked_run_id`; other HTTP errors and malformed data fail the
stage without marking that episode checked. Completed checks are retained when
the user starts a new pipeline run. Empty successful checks are not automatically
rechecked; a separate recheck mechanism can be added later.
