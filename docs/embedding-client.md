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
keeps the local service optional when using a remote server. Commands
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
is resolvable inside the Compose network. A remote server uses its own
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
The integration workflow no longer builds the legacy embedding job image. The obsolete
file-based commands and job Dockerfile have been removed. The MCP/query encoder
is preserved in `radiofrance.libs.embedding_model.encoder` with unchanged behaviour.

## Choose a local or remote deployment

The endpoint is a deployment setting in `.env`, not part of vector identity. Both
embedding tasks use it. Change it between runs, then recreate Airflow; a plain
`restart` does not apply changed Compose environment settings. Do not change the
endpoint during an active run. A different server must still match the identity
frozen on the run, including model revision and precision.

For the local published CPU service:

```dotenv
RF_EMBEDDING_ENDPOINT=embeddingserver:8001
RF_EMBEDDING_CONCURRENCY=8
RF_EMBEDDING_REQUEST_BATCH_SIZE=1
```

Start the service using the commands above. For a remote server, set the address
and **published gRPC port reachable from the Airflow container** instead. For
example, if the P50 publishes gRPC on its LAN address at port 8093:

```dotenv
RF_EMBEDDING_ENDPOINT=192.168.0.57:8093
RF_EMBEDDING_CONCURRENCY=8
RF_EMBEDDING_REQUEST_BATCH_SIZE=1
```

This is an address example, not a check of the P50's current deployment. Start
its GPU image using the embeddingserver repository's deployment instructions.
The remote host must publish the port on its private/LAN interface rather than
only `127.0.0.1`; allow access from the T480s. For EC2 use a reachable private
network address and permit gRPC only from that network. The current client uses
plaintext gRPC without authentication, so it is intended for trusted networks.
The model runs remotely; weights and GPU libraries are not installed in Airflow.

Apply and verify either configuration from the project root:

```bash
docker compose up -d --wait airflow
docker compose exec -T airflow python -m radiofrance.libs.embedding_client.check
```

Run the check after rebuilding Airflow when updating source code. It verifies
container-to-server connectivity, readiness, identity and real inference using
the current configuration file; it writes no database records. Pipeline tasks
separately validate against their own frozen database run identity. No local
embedding service is required for a remote deployment. When switching away from
a previously running local service, release its memory explicitly:

```bash
docker compose --profile embedding stop embeddingserver
```

Neither the DAG nor the client starts, stops or replaces servers. Keep the chosen
server available for the run, and stop it when processing is finished. A lost
server fails the embedding task; restore the service, check it and start a new
parent run to reuse completed database results.

## Monitoring and diagnostics

`radiofrance_pipeline` → `monitor_run` → Logs shows the configured gRPC endpoint,
request concurrency and texts per request once, alongside selected shows and
the existing progress tables. Its rates and duration estimates use **committed
database results**. During transcript embedding a complete episode becomes
visible together, so the table can remain unchanged while inference is running.

Each embedding child DAG's `embed` log reports readiness, the number of texts
submitted and the number of validated vectors received with elapsed round-trip
time. These messages contain no document text. Round-trip time includes client
scheduling and the service queue/inference/response; it excludes database commits
and is not GPU compute time. A failed call has no success message.

For the local service, inspect `docker compose --profile embedding logs --tail
100 embeddingserver`. The CI workflow checks inference from inside Airflow before
triggering the pipeline, then keeps service and task logs in its diagnostics.

The [CPU validation report](embedding-client-validation.md) records the real
pipeline run, server-loss recovery and successful cached rerun with Triton offline.
The same report records successful remote P50 Quadro GPU validation and a cached
rerun with the GPU server stopped.
