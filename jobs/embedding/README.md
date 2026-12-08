# Database-backed transcript embeddings

`radiofrance_transcript_embedding` now runs `python -m embedding.transcript_database_job` with the
application database run ID and show. It reads selected chunk text from
PostgreSQL, loads the offline model once when needed, and commits a complete
embedding set per episode. Start a new pipeline run after failure; complete sets
are reused. The image needs the database connection on the Compose network and
the pinned model cache mounted read-only. Rebuild the embedding image and Airflow
to pick up changes. Transcript embeddings and remotely generated description embeddings are committed
directly to the database.

Compatibility is identified by model ID and revision, FP32, 256 dimensions,
normalization, document/query formatting and token limit. Batch size, thread
count, runtime and installed package versions are not identity fields. Legacy
model rows may contain those extra fields; matching the compatibility fields
reuses their sets without rewriting existing registrations or vectors. Multiple
legacy model IDs may correspond to one compatibility identity.

## Model configuration and run identity

The default configuration is
[`src/radiofrance/config/embedding.json`](../../src/radiofrance/config/embedding.json).
It records model ID, pinned revision, precision, dimensions, normalization,
transcript document prefix, query prefix and token limit. Batch size and thread
count remain worker runtime options. The current runtime requires FP32,
normalized 256-dimensional vectors; unsupported dimensions or precision fail
before run creation. The description document template remains
`title: {title} | text: {description}` and has its own model registration.

Compose mounts this configuration read-only into Airflow. To select another
file, set its absolute **host path** in `.env`:

```dotenv
RF_EMBEDDING_CONFIG=/absolute/path/to/embedding.json
```

When the file path changes, recreate Airflow to update the mount. Editing the
contents of the mounted file applies to the next new pipeline run. New runs
register the model in `embedding_model` and set `runs.model_id` in the same
transaction that creates the run and its show selection. Retrying an existing
run keeps its stored model even if the file changes or disappears.

Both workers read that frozen identity from PostgreSQL, including the exact
cached revision and encoder settings. They do not reread the config file or
choose a new run model. The selected snapshot must already be downloaded into
the mounted Hub cache. Other models must be compatible with the existing
SentenceTransformers runtime and database; changing pipeline model selection
does not reconfigure the MCP query encoder or regenerate existing embeddings.

The stage order is download → transcripts → chunks → **description embeddings**
→ **transcript embeddings** → catalogue. Transcript embedding launches its own
container, loads the model only when work exists and exits afterward. Thus a
failure during transcript embedding leaves completed descriptions searchable.

After upgrading, rebuild the download, embedding and Airflow images before
starting a new run (no database migration or volume reset):

```bash
sudo docker build -f jobs/download/Dockerfile -t radiofrance-download:dev .
sudo docker build -f jobs/embedding/Dockerfile -t radiofrance-embedding:dev .
sudo docker compose build airflow
sudo docker compose up -d --no-deps airflow
```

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

`radiofrance_description_embedding` now calls the asynchronous
`embedding.description_database_job` from a regular Airflow Python task.
Inference uses the published Triton CPU service, not the local embedding image.
See [client setup](../../docs/embedding-client.md) for startup and rebuilding Airflow.
It selects nonblank descriptions in the database run, reuses compatible vectors
whose saved title and description match, and commits each new vector with its
source text. The description document template has its own compatibility identity;
its base model must match the transcript model registered for the run. Thread and
batch settings do not change that identity. If metadata changes during encoding,
the result is rejected. After failure, start a new pipeline run to continue.
