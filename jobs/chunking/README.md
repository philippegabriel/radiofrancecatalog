# Database-backed chunking stage

The `radiofrance_chunk` DAG now invokes `python -m chunking.database_job` in the
chunking container with a database run ID and show. The job selects unchecked
chunk sets for the run's recorded strategy, reads transcript segments from
PostgreSQL and commits each episode's complete chunk set atomically. It rejects
a strategy that does not match the code and transcripts with inconsistent
segment counts or ordering.

Database connection settings use the standard libpq environment variables. The
container runs on the Compose network and requires the application database
credentials. Rebuild the chunk image and recreate Airflow to pick up the change.
The pipeline remains in transition until the embedding stages are migrated.

On failure, start a new pipeline run: committed chunk sets are reused and the
interrupted episode is processed again.

## Previous file-based chunking job

The instructions below describe the retained `chunking.job`; the current
Airflow DAG uses the database-backed command above.

# Chunking

The full `radiofrance_pipeline` DAG runs this stage automatically. For recovery,
trigger `radiofrance_chunk` with `download_run` set to `<UTC timestamp>/download`.
See [storage and setup](../../docs/storage.md) for directories and rebuild commands.

Only transcripts listed by the selected download manifest are processed. The
segment-character strategy targets 1,000 characters with a 300-character minimum.
Per-episode CSVs retain the seven-column format: episode ID, chunk number, start
and end segment indices, start and end timestamps, and text.

Files accumulate under `data/chunks/segment-characters-v1-1000-300`. Completion
manifests live under `data/runs/<timestamp>/<show>/chunk/`. Existing CSVs are
validated and reused by episode ID and strategy. No network or model inference is needed.

Native example (choose an existing download and a new output timestamp):

```bash
uv run --locked --group test python -m chunking.job \
  --data-root data \
  --download-manifest data/runs/2026-11-03_14-30-00-000000Z/SHOW/download/manifest.json \
  --output-dir data/runs/2026-11-03_14-30-00-000000Z/SHOW/chunk
```

The data mount is writable for corpus publication. Files are published atomically;
already completed corpus files survive a failed stage and can be reused. A manifest
is published only after successful processing. Empty source sets are valid.
