# Full database segment-token audit — 10 December 2026

## Result

**15,128,268 database segments were scanned; the largest standalone
formatted segment contains 552 tokens.** No sampling,
character-length filter or chunk-strategy filter was used. Empty segments: 0.
The consistent read-only snapshot began at 2026-12-10T16:17:51.518566+00:00 and
completed at 2026-12-10T16:28:46.867790+00:00. Counting took 655.35 seconds
(10.92 minutes), including writing per-segment counts.

| Ceiling | Segments exceeding it | Percentage |
|---|---:|---:|
| 384 | 78 | 0.000516% |
| 512 | 1 | 0.000007% |
| 768 | 0 | 0.000000% |
| 1024 | 0 | 0.000000% |

The longest segment is episode **9296**, original segment index
**463**, from **les-nuits-de-france-culture**:
“Récits de naufrages par des pécheurs, des sauveteurs, des survivants”, broadcast 2024-07-18 22:16:45+00:00.
Its stripped text has 552 characters and its full embedding
input has 552 tokens.

| Episode | Segment index | Characters | Formatted tokens | Show |
|---:|---:|---:|---:|---|
| 9296 | 463 | 552 | 552 | les-nuits-de-france-culture |
| 33806 | 312 | 446 | 455 | les-pieds-sur-terre |
| 30272 | 32 | 446 | 455 | les-nuits-de-france-culture |
| 20945 | 289 | 446 | 455 | les-nuits-de-france-culture |
| 11458 | 32 | 446 | 455 | les-nuits-de-france-culture |
| 7905 | 32 | 446 | 455 | les-nuits-de-france-culture |
| 94737 | 423 | 449 | 453 | les-nuits-de-france-culture |
| 16419 | 423 | 449 | 453 | les-nuits-de-france-culture |
| 9642 | 423 | 449 | 453 | les-nuits-de-france-culture |
| 5625 | 423 | 449 | 453 | les-nuits-de-france-culture |

## Exact counting contract

- Model: `google/embeddinggemma-2`.
- Pinned tokenizer revision: `914f7f89142e33e77833254d9c9b90c3cef7303b`.
- Standalone Tokenizers 0.23.3, from the pinned local tokenizer.json; no model weights.
- Input: `document_prefix + segment.text.strip()`.
- Prefix: `title: none | text: `.
- Special tokens included; padding and truncation disabled.
- Database model identity used for the measurements: **51**.

There were **0** segments below 384
characters that exceeded 384 tokens. This character filter happened to be safe
for this measured snapshot, but it is not a general tokenizer bound. The earlier
failing segment (episode 218, segment 480) has 434 characters and 443 formatted
tokens, demonstrating that tokens can outnumber characters.

## Meaning for the chunk limit

A ceiling of at least **552** covers every existing individual segment in this
snapshot. This does not guarantee future transcripts will fit, and does not imply
that older multi-segment chunks fit: their combined inputs were not measured by
this segment audit. The segment-aware chunker must retain its exact combined-text
check. Standalone segment counts must not be summed to measure chunk lengths.

The chunking algorithm need not change. A future ceiling change is nevertheless
a different frozen strategy configuration; new runs must record that ceiling and
use a server advertising matching capacity. Existing strategy records, chunks,
vectors and run settings have not been rewritten. No compilation or deployment
was performed by this audit. Benchmark a larger compiled shape before adopting it.

## Database persistence and reproducibility

The additive schema is in
[`60-segment-token-counts.sql`](../../services/database/init/60-segment-token-counts.sql).
`transcript_segment_token_count(episode_id, seq, model_id, token_count)` stores the
full formatted input count, qualified by `embedding_model.configuration`.
Counts cover the audit snapshot; newly acquired segments are not automatically
measured yet. Missing counts mean unmeasured, not zero.

Sources:
- [Audit script](audit_segment_tokens.py), with read-only SQL under `token-audit-sql/`.
- [Full distribution and longest IDs](segment-token-audit-2026-12-10.json).
- [Atomic bulk importer](import_segment_token_counts.py), which checks the model
  identity, foreign keys, row total, maximum and over-384 count before committing.

The temporary CSV contains only identifiers and counts, not transcript text.

## Verified database result

The import committed and was checked against the current source table at
2026-12-10T16:35:34.116818+00:00: **15,128,268 measured /
15,128,268 source segments, zero missing**. Maximum: 552 tokens;
78 segments exceed 384 and one exceeds 512. Model ID: 51. The table and its
primary-key index occupy 1,159,651,328 bytes (1.08 GiB).
See [database verification](segment-token-audit-2026-12-10-database.json).

The temporary identifier/count CSV was removed after verified database
persistence. The compact report and exact histogram remain on disk.

Validation: project Pyright and explicit audit/importer Pyright both passed;
the disposable database first-start/setup test passed with the additive schema.
