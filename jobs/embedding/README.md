# Database-backed transcript embeddings

`radiofrance_transcript_embedding` now runs `python -m embedding.transcript_database_job` with the
application database run ID and show. It reads selected chunk text from
PostgreSQL, loads the offline model once when needed, and commits a complete
embedding set per episode. Start a new pipeline run after failure; complete sets
are reused. The image needs the database connection on the Compose network and
the pinned model cache mounted read-only. Rebuild the embedding image and Airflow
to pick up changes. Both transcript and description embeddings are committed
directly to the database.

Compatibility is identified by model ID and revision, FP32, 256 dimensions,
normalization, document/query formatting and token limit. Batch size, thread
count, runtime and installed package versions are not identity fields. Legacy
model rows may contain those extra fields; matching the compatibility fields
reuses their sets without rewriting existing registrations or vectors. Multiple
legacy model IDs may correspond to one compatibility identity.

## Download the model on the host

Use the Hugging Face CLI, without sudo or `--local-dir`:

```bash
hf download google/embeddinggemma-2 --revision 914f7f89142e33e77833254d9c9b90c3cef7303b
```

If the CLI is installed in the project environment, use
`venv/radiofrance/bin/hf` instead of `hf`. Authenticate on the host if required.
The standard cache is `~/.cache/huggingface/hub`. The job also honors
`HF_HUB_CACHE`, `HF_HOME` and `XDG_CACHE_HOME` for native execution.

There is no separate container preparation mode. The image contains the runtime;
it expects the pinned model to be cached before starting. Missing or corrupt
model files cause a clear failure. Processing does not download anything.

## Build and run through Airflow

Build the image from the project root:

```bash
sudo docker build -f jobs/embedding/Dockerfile -t radiofrance-embedding:dev .
```

`airflow/configure` records the host Hugging Face Hub cache path as
`RF_HF_HUB_CACHE` in `.env`. Airflow mounts this cache read-only in the sibling
worker container. Mount the entire `hub` directory because snapshot links may
reference shared blobs. The model is loaded once per job and is never downloaded
by the worker. Defaults are batch size 1 and four CPU threads.

Trigger `radiofrance_pipeline` to run both embedding stages for its selected
shows and dates. The transcript stage selects chunks in the database run, and
commits each complete episode's set atomically. A new pipeline run reuses
compatible completed sets after an interruption. Documents use
`title: none | text: `; search queries use `task: search result | query: `.

The previous file-based embedding job is retained for legacy tooling; its
manifests and NPY output are not part of the current Airflow pipeline.

## Checks

```bash
uv run --locked --group test python -m unittest jobs.embedding.test.test_transcript_embedding_job
uv run --locked --group test pyright
```

## Database-backed description embeddings

`radiofrance_description_embedding` invokes
`python -m embedding.description_database_job` in the same embedding image.
It selects nonblank descriptions in the database run, reuses compatible vectors
whose saved title and description match, and commits each new vector with its
source text. The description document template has its own compatibility identity;
its base model must match the transcript model registered for the run. Thread and
batch settings do not change that identity. If metadata changes during encoding,
the result is rejected. After failure, start a new pipeline run to continue.
