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

## Pending

The P50 was unavailable, so remote Quadro GPU validation remains pending.
When available, point `RF_EMBEDDING_ENDPOINT` at its published gRPC address,
recreate Airflow and follow [the remote deployment checks](embedding-client.md).
Use a fresh disposable sample for inference; fully cached episodes deliberately
skip the server and therefore cannot validate a GPU backend.
