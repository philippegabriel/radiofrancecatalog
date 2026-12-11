# Database-backed chunking stage

The `radiofrance_chunk` DAG invokes `python -m chunking.database_job` in the
chunking container with a database run ID and show. It reads selected transcripts
from PostgreSQL and commits each episode's complete chunk set atomically, together
with standalone token counts for every original segment in
`transcript_segment_token_count`. Counts use the run's frozen model configuration,
include the document prefix and special tokens, and measure full stripped text
even for oversized or blank segments. Existing complete sets are reused without
backfilling historical counts.

## Token-bounded whole-segment chunks

The `segment-tokens` version 2 strategy uses a **512-token** ceiling without
character thresholds or small-tail merging. Before adding a segment, the chunker
tokenizes the entire candidate text, including the embedding model's document
prefix and special tokens. If it would exceed the ceiling, a new chunk starts.
Original segment indices, speakers and timestamps are preserved. Segments are
never split or reordered, and chunks never cross transcript boundaries.

An oversized segment becomes a singleton chunk referencing its full original
segment. At embedding time only, its input text is truncated to a fitting prefix,
preferably at a word boundary. A word exceeding the entire budget falls back to
a Unicode character boundary. The embedding task logs a warning with episode,
segment and original/retained token counts. No truncation record or derived text
is stored; original transcript text and passage retrieval remain unchanged.

Set `RF_CHUNK_MAX_TOKENS` in `.env` before creating a new run to change the ceiling.
It must be positive and no larger than the embedding model's configured limit;
choose a ceiling supported by the deployed server. The run's strategy records
the ceiling, truncation policy, tokenizer model and pinned revision, document
prefix and inclusion of special tokens. Start a new run for these settings;
version-1 runs are not supported by the version-2 worker. Existing chunks and
embeddings are retained under their original strategies and never relabelled.
A changed strategy is the default for episodes without chunks. Existing complete
chunk sets and compatible vectors are reused together, preserving their original
boundaries. The database enforces one chunk set per episode; its strategy records
how it was created. Changing chunking alone never triggers a rebuild.
A different embedding model needs new vectors for those existing chunks; the
new-run token ceiling does not retroactively redefine legacy chunk boundaries.
This code change does not migrate or process existing data.

## Dependencies and deployment

The lightweight `chunking` uv group adds the standalone Rust `tokenizers` library.
No PyTorch, Transformers, SentenceTransformers or model weights are loaded.
The exact `tokenizer.json` must already exist in the Hugging Face cache, normally
populated when preparing the embedding server. There is no download fallback.
Compose passes the host cache location (`RF_HF_HUB_CACHE`, defaulting to
`~/.cache/huggingface/hub`) to Airflow; the chunk task mounts it at `/models`
read-only. Airflow mounts the same cache read-only at
`/opt/radiofrance/tokenizer-cache` to bound oversized embedding inputs, using only
the tokenizer and no model weights. It also requires the usual libpq database credentials and Docker network.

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
