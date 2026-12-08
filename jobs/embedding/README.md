# Database-backed embedding stages

Both embedding stages run as Python tasks inside Airflow and send formatted
texts to the published Triton service. They load no model weights in Airflow.
See [client and service setup](../../docs/embedding-client.md) for configuration,
startup, rebuilding Airflow and smoke tests. The pipeline no longer requires
building the legacy embedding job image.

The stage order is download → transcripts → chunks → **description embeddings**
→ **transcript embeddings** → catalogue. Completed descriptions remain searchable
if later transcript processing fails.

## Model configuration and compatibility

The default configuration is
[`src/radiofrance/config/embedding.json`](../../src/radiofrance/config/embedding.json).
It records model ID, pinned revision, precision, dimensions, normalization,
transcript document prefix, query prefix and token limit. Current vectors are
normalized FP32 with 256 dimensions. Runtime batching and thread counts do not
identify vector compatibility.

Compose mounts this file read-only into Airflow. `RF_EMBEDDING_CONFIG` may select
another absolute host path; recreate Airflow when changing that path. New runs
register the selected model in the database when created. Both stages read the
frozen run identity, never the current configuration file. The server must
advertise the same inference identity; the client rejects mismatches before
sending text. Changing this configuration does not reconfigure the server or
MCP query encoder, or regenerate compatible existing vectors.

## Description embeddings

`radiofrance_description_embedding` calls the asynchronous
`embedding.description_database_job.embed_descriptions`. It selects bounded pages
of nonblank descriptions lacking a matching vector, formats
`title: {title} | text: {description}`, and encodes through Triton. After a page
is fully returned and validated, vectors are committed individually with their
source text. Changed source text is rejected at publication. The description
template has its own model registration.

## Transcript embeddings

`radiofrance_transcript_embedding` calls the asynchronous
`embedding.transcript_database_job.embed_episodes`. It selects missing compatible
chunk sets from the database run and reconstructs each episode's chunk texts in
order. It prepends the run's document prefix exactly once and uses the shared
client's bounded concurrent requests. It commits a complete episode set in one
transaction. Empty chunk sets need no inference.

Both stages open a single server connection lazily and reuse it for their task.
They skip compatible completed work, including legacy registrations with extra
runtime fields. Failures propagate without automatic retries. Start a new
pipeline run to reuse completed work and redo the interrupted page or episode;
no partial results are cached on disk.

## Validation and query encoding

```bash
uv run --locked --group test pyright
bash services/database/test/test-pipeline
uv run --locked --group test python -m unittest tests.test_embedding_client
```

The obsolete manifest/NPY batch jobs, their tests and Dockerfile have been
removed. The local model implementation needed by MCP and `query_to_embedding.py`
lives in `src/radiofrance/libs/embedding_model/encoder.py`. Its FP32 query model
behaviour is unchanged; pipeline stages use only the remote client.

Standalone database-stage commands are `rf-embed-descriptions` and
`rf-embed-transcripts` (or their `embedding.*_database_job` modules). They require
`--database-run-id` and `--show`, libpq connection settings, and the Triton endpoint.
Run them in the Airflow/test environment; the old `rf-embed` command is removed.
