# Database-backed chunking stage

The `radiofrance_chunk` DAG invokes `python -m chunking.database_job` in the
chunking container with a database run ID and show. It reads selected transcripts
from PostgreSQL and commits each episode's complete chunk set atomically.

## Token-bounded whole-segment chunks

The new `segment-tokens` version 1 strategy retains the 1,000-character target
and 300-character small-tail threshold, with a hard ceiling of **384 tokens**.
Before adding a segment, the chunker tokenizes the entire candidate text,
including the embedding model's document prefix and special tokens. If it would
exceed the ceiling, a new chunk starts. A small final chunk is merged only when
the combined input fits. Original segment indices, speakers and timestamps are
preserved; segments are never split and inputs are never silently truncated.

A single segment exceeding the ceiling fails with the episode ID, original
zero-based segment index and actual token count. No chunks or completion record
are committed for that episode. Previously completed episodes remain committed.
Start a new pipeline run after resolving a failure; automatic retries are disabled.

Set `RF_CHUNK_MAX_TOKENS` in `.env` before creating a new run to change the ceiling.
It must be positive and no larger than the embedding model's configured limit;
choose a ceiling supported by the deployed server. The run's strategy records
the ceiling, character thresholds, tokenizer model and pinned revision, document
prefix and inclusion of special tokens. Retrying an existing run uses these
frozen settings. A changed ceiling, revision or prefix creates a separate strategy;
existing character-based chunk sets and their embeddings are never relabelled.
**A new strategy requires new chunks and transcript embeddings when a run is
started for those episodes.** This change does not migrate or process existing data.

## Dependencies and deployment

The lightweight `chunking` uv group adds the standalone Rust `tokenizers` library.
No PyTorch, Transformers, SentenceTransformers or model weights are loaded.
The exact `tokenizer.json` must already exist in the Hugging Face cache, normally
populated when preparing the embedding server. There is no download fallback.
Compose passes the host cache location (`RF_HF_HUB_CACHE`, defaulting to
`~/.cache/huggingface/hub`) to Airflow; the chunk task mounts it at `/models`
read-only. It also requires the usual libpq database credentials and Docker network.

After changing this code, rebuild the chunk image and Airflow image and recreate
Airflow to apply its environment settings:

```bash
docker build -f jobs/chunking/Dockerfile -t radiofrance-chunk:dev .
docker compose build airflow
docker compose up -d --wait airflow
```

## Previous file-based chunking job

The instructions below describe the retained `chunking.job`; the current
Airflow DAG uses the database-backed command above.

# Chunking

This retained command uses the original character-only strategy and CSV cache.
It is separate from the database pipeline and does not apply the new token ceiling.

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
