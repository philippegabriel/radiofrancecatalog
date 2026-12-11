# Embedding input-length audit — 9 December 2026

> Historical audit: the two-shape recommendation below was subsequently replaced
> by the 512-token, whole-segment strategy described in
> [the chunking guide](../../jobs/chunking/README.md). Existing chunks and compatible
> vectors are retained. Measurements below are unchanged.

## Recommendation

Retain the existing 384-token compiled shape and add a 1,024-token shape.
Route each formatted input to the smallest fitting shape. This covers every
current database input: 98.92% of current-strategy transcript chunks and all
episode descriptions fit 384; the remaining 15,494 transcript chunks fit 1,024.
No input needs truncation. Larger compiled shapes are unnecessary for this
measured corpus.

This does not establish a future 8,192-token contract. The current CPU/Quadro
service and pipeline configuration advertise 8,192 tokens. A service implementing
only these two shapes must advertise its actual 1,024-token maximum; changing
that client/server contract is a separate implementation step. Future inputs
above 1,024 must be explicitly rejected or handled by a deliberately chosen
additional shape/fallback. Do not silently truncate them or advertise unsupported
capacity.

## Corpus and method

Full scan, not a sample: 1,648,985 inputs were counted in 373.66 seconds using
standalone Tokenizers 0.23.3, the pinned
`google/embeddinggemma-2` revision
`914f7f89142e33e77833254d9c9b90c3cef7303b`, and its existing local tokenizer.json.
Padding and truncation were disabled; model special tokens were included.
No model weights were loaded and no embeddings generated.

The PostgreSQL reads used one REPEATABLE READ, read-only transaction with
server-side cursors. Transcript segments were streamed once, then reconstructed
per chunk exactly as the pipeline does: strip each segment, omit blank segments,
join with a space and prepend `title: none | text: `. Descriptions used
`title: {trimmed title or none} | text: {trimmed description}`.
All nonblank episode descriptions selected by the pipeline's SQL eligibility
rule were included. Existing vectors, embedding-completion state, duplicate
texts and episode retransmissions did not filter the audit.

The database volume existed, but its container was absent. Only PostgreSQL was
started for the audit. It was stopped when the scan finished. No schema, corpus
records, vector values, production embedding configuration or other services
were changed.

## Exact distributions

| Input set | Count | Median | P95 | P99 | P99.9 | Maximum |
|---|---:|---:|---:|---:|---:|---:|
| Current transcript strategy 1 | 1,437,649 | 289 | 346 | 387 | 479 | 949 |
| Deprecated transcript strategy 2 | 187,016 | 282 | 334 | 367 | 409 | 705 |
| Episode descriptions | 24,320 | 83 | 116 | 130 | 164 | 312 |

Strategy 1 is `segment-characters`, version 1, target 1,000 characters,
minimum 300 characters. Strategy 2 is explicitly marked
`segment-characters-duplicate`, consolidated into strategy 1. It is reported
separately so deprecated inputs do not distort the current workload percentages.
Percentiles use the exact nearest-rank method. Mean lengths are respectively
291.32, 284.84 and 79.94 tokens.

| Maximum input tokens | Current chunks fitting | Current chunk coverage | Descriptions fitting |
|---:|---:|---:|---:|
| 384 | 1,422,155 | 98.92227% | 24,320 / 24,320 |
| 512 | 1,436,956 | 99.95180% | 24,320 / 24,320 |
| 768 | 1,437,643 | 99.99958% | 24,320 / 24,320 |
| 1,024 | 1,437,649 | 100% | 24,320 / 24,320 |
| 2,048 | 1,437,649 | 100% | 24,320 / 24,320 |
| 4,096 | 1,437,649 | 100% | 24,320 / 24,320 |
| 8,192 | 1,437,649 | 100% | 24,320 / 24,320 |

A 512-token fallback would still reject 693 current chunks; 768 would reject six.
A 1,024-token fallback covers them all while keeping the existing 384-token fast
path for almost all work. Compiling a separate shorter description bucket could
be investigated later as a throughput optimization; it is not needed for coverage.

The longest current chunk is episode 18963, chunk 10, from
`les-nuits-de-france-culture`, at 949 tokens. The longest description is episode
23759 from the same show, at 312 tokens. Full histograms and the ten longest
input IDs in each group are in [the machine-readable result](token-length-2026-12-09.json).

## Reproduction

Source: [audit_token_lengths.py](audit_token_lengths.py), with selection SQL
alongside it in `token-audit-sql/`. It reads the application database through
local libpq settings, falling back to the existing Compose `.env` credentials;
credentials are never included in the output. The script assumes the pinned
local Hugging Face cache and the current RadioFrance database schema.

A small isolated environment is sufficient:

```sh
uv venv --python 3.12 /tmp/radiofrance-token-audit-venv
uv pip install --python /tmp/radiofrance-token-audit-venv/bin/python \
  tokenizers==0.23.3 psycopg2-binary==2.9.13
TOKENIZERS_PARALLELISM=true RAYON_NUM_THREADS=4 \
  /tmp/radiofrance-token-audit-venv/bin/python \
  docs/performance/audit_token_lengths.py \
  --output data/audits/token-length-2026-12-09.json
```

The standard project-root Pyright check passed. A separate Pyright check of the
audit script against its isolated tokenizer/database environment also passed.
No database writes or AWS resources are required. Performance and memory of a
new 1,024-token compiled model have not been tested by this audit.
