# Triton client validation — 8 December 2026

CPU validation ran on the T480s using a freshly built Airflow image and the
published `ghcr.io/philippegabriel/embeddingserver:triton.cpu-latest` image.
The pulled image reference was:

```text
ghcr.io/philippegabriel/embeddingserver@sha256:35b122fb7fa14ecb951dc3bc83efe1a6568818a077ab4bb80296f076ec7ffd43
```

The application used the pinned EmbeddingGemma 2 revision, FP32 computation,
normalized 256-dimensional vectors, request batch size 1 and concurrency 8.
Airflow contained neither PyTorch nor SentenceTransformers.

## Isolation and sample

A temporary Compose project had its own database and Airflow volumes, Docker
network, host ports and catalogue directory. It did not connect to the production
database or replace the normal Airflow image. The test reused the existing Hub
model cache and copied the API key into its temporary directory without printing
it. The stack and copied credentials were removed after validation.

The fixed two-episode sample is `ci/fixtures/le-cours-de-l-histoire.json`.
The normal Airflow hierarchy ran acquisition, chunking, description embedding,
transcript embedding and HTML catalogue generation.

| Database result | Count |
| --- | ---: |
| Episodes | 2 |
| Transcript segments | 625 |
| Chunks | 98 |
| Transcript vectors | 98 |
| Description vectors | 2 |

The existing `ci/verify-integration.sql` assertions passed: fixed episode IDs,
segment counts, complete vector sets, normalization, 256 dimensions, matching
description source text and no new artefacts created by the cached rerun.
The catalogue manifest and HTML were also verified against both episode IDs.

## Failure and recovery

1. An inference smoke test succeeded from inside Airflow.
2. Both description embeddings completed. During the first transcript episode's
   49-text request set, the temporary Triton container was killed.
3. The transcript task, coordinator and parent failed without automatic retries.
   PostgreSQL retained both description vectors and no transcript embedding set
   or partial transcript vector rows.
4. Triton was restored and the cleaned Airflow image deployed. A new parent run
   reused the descriptions and completed both transcript sets: 98 vectors.
5. Triton was stopped after that successful run. A second parent run completed
   with the server offline, reusing all committed artefacts and regenerating
   the HTML catalogue. No inference service was needed for cached work.

The first test setup attempt had an incorrect Docker socket group inside the
temporary Airflow container. That setup error was corrected before these checks;
it required no application-code change or production configuration change.

## Automated checks

- Pyright: no errors or warnings.
- Maintained job, query-model and client tests: 27 passed.
- Disposable database tests: 39 passed.
- Airflow tests: 27 passed; all eight maintained DAGs parsed.
- MCP tests in the separate environment: 10 passed.
- Locked metadata, command entry points, shell syntax and patch formatting passed.
- The relocated MCP/query encoder and cache helper implementations were compared
  structurally with their originals and were unchanged.

These are correctness and recovery checks, not a throughput benchmark.
No GitHub workflow was dispatched for this increment.

## Remote Quadro validation — 8 December 2026

The same fixed two-episode pipeline passed using Airflow on the T480s and Triton
on the P50's Quadro M2000M, driver 580.196.11. The published GPU image was:

```text
ghcr.io/philippegabriel/embeddingserver@sha256:d5429c7dd0c4b1fbbeaac8b3f3d59c47b8e16358a0cd4795bf4777295db9138f
```

The test used a fresh disposable Compose project, database and Airflow volumes,
catalogue directory, and separately tagged images built from RadioFrance commit
`b764c3590b8cfc57a255e40ec2178c793e745c18`. The production database and configuration
were untouched. Only gRPC was published on the P50's LAN interface; HTTP and metrics
remained on loopback. No Hugging Face token was transferred; the server reused its
existing pinned model cache.

The client endpoint was `192.168.0.57:8093`, concurrency 8, request batch size 1,
and server maximum batch size 4. The container-to-server inference smoke test
passed. Airflow had the Triton client installed and no PyTorch installation.

The first parent run succeeded in **144.22 seconds**, generating the same counts
as the CPU test above: two episodes, 625 transcript segments, 98 chunks, 98
transcript vectors and two description vectors. Its two 49-chunk inference calls
took **7.20 and 7.13 seconds**, approximately **6.84 chunks/s** across the two calls.
The complete transcript embedding task took **15.27 seconds**, including database
work and task overhead. Description inference took **0.16 seconds** and its task
took **0.90 seconds**. These are one small real-pipeline sample, not a controlled
hardware comparison. GPU samples recorded up to 100% utilization during inference.

Triton recorded 102 successful inferences (two smoke-test texts plus 100 pipeline
texts), no failed requests, and dynamic batches up to four. After the first run,
the P50 server was stopped. A second parent run succeeded with the server offline;
the integration SQL verified that it created no replacement artefacts. Both runs'
database assertions and generated catalogue checks passed, including vector
dimensions, normalization and description source-text consistency.

The temporary P50 container/network, T480s stack/volumes, copied API key and
separately tagged test images were removed after evidence collection. The published
GPU image and existing model cache remain on the P50. Raw validation evidence was
retained under `/tmp/radiofrance-quadro-evidence/` on the T480s. Pyright passed with
zero errors and warnings. No application-code change was needed for the remote GPU.

## Preparation/embedding phase validation — 10 December 2026

The local parent run `manual__2026-12-10T22:06:45.578580+00:00` completed
successfully after the phase refactor, token-only chunking and cross-strategy reuse
changes. Its earlier queued time is excluded: actual execution ran from
22:12:35 to 22:17:08 UTC, approximately 4 minutes 34 seconds.

Airflow metadata was checked read-only on 11 December. All six parent tasks
succeeded, including `monitor_run` and catalogue generation. The preparation
coordinator finished at 22:14:11 UTC; embedding started at 22:14:13 UTC, confirming
the preparation/embedding barrier. Embedding finished at 22:17:01 UTC, before
catalogue generation started. This is functional pipeline evidence, not a
controlled inference-throughput benchmark. No server lifecycle management was
introduced in this increment.
