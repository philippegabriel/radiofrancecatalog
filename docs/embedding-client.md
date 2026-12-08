# Triton embedding client

RadioFrance's remote inference client lives in
`src/radiofrance/libs/embedding_client/`. It uses NVIDIA's asynchronous gRPC client;
it does not load SentenceTransformers, PyTorch, tokenizers or model files.

Both description and transcript embedding now run inside Airflow using this
client and the published Triton CPU service. No schema migration is required.

## Run the published CPU service

Only the published Triton CPU image is configured here:

```text
ghcr.io/philippegabriel/embeddingserver:triton.cpu-latest
```

There is no build context or FastAPI CPU variant. The `embedding` Compose profile
keeps the service opt-in while the pipeline stages are being migrated. Commands
below start only this service; Airflow and PostgreSQL are not required.

```bash
mkdir -p "${HOME}/.cache/huggingface/hub"
docker compose --profile embedding pull embeddingserver
docker compose --profile embedding up -d --no-build --wait --wait-timeout 1800 embeddingserver
```

Compose uses `RF_HF_HUB_CACHE` from the existing `.env` when set, otherwise
`~/.cache/huggingface/hub`. The cache must exist and be writable by `RF_UID:RF_GID`
(default 1000:1000). The service reuses a complete pinned model or downloads it
at startup, and becomes ready after the model loads. Export `HF_TOKEN` if access
requires it. For the existing ignored RadioFrance token file:

```bash
# Keep shell tracing disabled; do not print this variable or expanded Compose config.
set +x
export HF_TOKEN="$(cat .hftoken)"
# Run the Compose up command above, then clear this shell variable.
unset HF_TOKEN
```

The published image supplies its model configuration. The client compares that
profile with the expected run identity; it never changes the server model. The
moving `latest` tag follows published builds from embeddingserver's main branch.
An explicit `pull` refreshes it; there is no local server build in this project.

## Smoke test from the T480s

```bash
RF_EMBEDDING_ENDPOINT=127.0.0.1:8093 \
  uv run --locked --group embedding-client \
  python -m radiofrance.libs.embedding_client.check
```

This checks readiness, the pinned model profile and tensor contract, then encodes
two formatted documents. It validates normalized FP32 vectors with 256 coordinates.
It does not access or write the database. This is a correctness smoke test, not a
throughput benchmark.

```bash
docker compose --profile embedding logs --tail 30 embeddingserver
docker compose --profile embedding stop embeddingserver
```

Stop this service specifically; do not use a project-wide `down` to stop just the
embedding service. The model cache persists. HTTP readiness is exposed on loopback
8092, gRPC on 8093, and metrics on 8094. Host port overrides use
`RF_EMBEDDING_HTTP_PORT`, `RF_EMBEDDING_GRPC_PORT` and `RF_EMBEDDING_METRICS_PORT`.

## Client configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `RF_EMBEDDING_ENDPOINT` | `embeddingserver:8001` | gRPC host:port, as reached from Airflow's Docker network |
| `RF_EMBEDDING_CONCURRENCY` | `8` | Maximum inference requests in flight per client |
| `RF_EMBEDDING_REQUEST_BATCH_SIZE` | `1` | Texts per request; must not exceed the advertised server limit |

Use `127.0.0.1:8093` for a host-side check. The Docker hostname `embeddingserver`
is resolvable inside the Compose network. A future remote server uses its own
reachable host:port; the current transport is plaintext gRPC for trusted networks.
The server has separate runtime settings `RF_EMBEDDING_SERVER_THREADS` (default 4)
and `RF_EMBEDDING_SERVER_MAX_BATCH_SIZE` (default 8); neither changes vector identity.
Airflow's Compose environment already passes the three client settings through.
Rebuild the Airflow image before running client code inside it.

## Calling convention and failure behaviour

```python
from radiofrance.libs.embedding_client.client import TritonEmbeddingClient

# identity must be the configuration frozen on the processing run, rather than
# rereading the current .env or model configuration file halfway through a run.
async with TritonEmbeddingClient(identity) as client:
    vectors = await client.encode_formatted(formatted_texts)
```

The caller supplies already formatted texts. Model ID, revision, precision,
dimensions, normalization and token limit must match exactly. Transcript document
prefixes and description title templates remain client-side concerns.

The client reads the server's maximum batch size and validates the TEXT/BYTES
and EMBEDDINGS/FP32 contract. A bounded worker pool keeps requests in flight,
accepts out-of-order completion, and returns vectors in original input order.
Triton can dynamically combine queued requests into encoder batches. The client
also checks output shape, dtype, finite values and unit normalization.

No inference retries or automatic server startup/replacement occur. Failed requests
cancel the other workers, propagate to the caller and return no partial result set.
Database transactions remain outside this library. The transcript stage commits
a complete episode atomically and redoes an interrupted episode on manual restart.

## Validation

```bash
uv run --locked --group test pyright
uv run --locked --group test python -m unittest tests.test_embedding_client
docker compose --profile embedding config --quiet
```

Tests cover compatibility rejection, bounded concurrency, out-of-order completion,
server readiness, batch limits, invalid vectors and cancellation without retries.
They use fake transports and require neither Docker nor model weights.

## Description stage

Rebuild and recreate Airflow after updating the source:

```bash
docker compose build airflow
docker compose up -d --wait airflow
docker compose --profile embedding up -d --no-build --wait --wait-timeout 1800 embeddingserver
```

Then trigger `radiofrance_pipeline` as usual. Description embedding still follows
chunking and precedes transcript embedding. The `embed` task is now a regular
Python task inside Airflow. It selects bounded pages (100 descriptions), formats
`title: {title} | text: {description}`, and sends asynchronous gRPC requests.
The request batch size and concurrency remain transport settings, separate from
the database page size. Airflow needs neither model weights nor PyTorch.

The model identity comes from the database run. Compatible vectors with matching
source text are reused; if there is no work, no server connection is opened. Each
page is fully encoded and validated before its vectors are committed individually,
with the existing source-text check. A failure retains previous commits; restart
the pipeline manually to select only missing or changed descriptions. No partial
responses or filesystem cache are persisted. No automatic retries or lifecycle
management are added. Stop the service explicitly when finished.

The manually triggered integration workflow also pulls and starts this published
CPU service, collects its logs and removes it during cleanup. Neither pipeline
embedding stage requires the legacy embedding image or a model cache in Airflow.

## Transcript stage

The `radiofrance_transcript_embedding` DAG also uses an Airflow Python task. It
runs after description embedding and connects lazily to the same configured
server. It reads the model and chunk strategy frozen on the database run, selects
missing compatible episode sets, reconstructs chunk texts in order and prepends
the stored `document_prefix` exactly once. Server-side batching and bounded
concurrent requests are handled by the shared client.

Each episode is encoded completely before its set and vectors are written in one
transaction. If inference or validation fails, the episode remains incomplete and
the task fails without retrying; earlier episodes remain committed. Start a new
pipeline run to reuse those sets and redo the interrupted episode. No partial
files or vectors are cached. Empty chunk sets can be completed without inference,
and a fully cached run does not connect to the server.

The same Airflow rebuild and Triton startup commands above apply to both stages.
The integration workflow no longer builds the legacy embedding job image. Old
file-based commands remain temporarily available for the later cleanup step; the
MCP query encoder is unchanged by these migrations.
