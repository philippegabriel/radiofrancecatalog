# Local token-only chunk packing comparison — 10 December 2026

## Representative result

The fixed sample contains **188 complete transcripts across eight shows**, with
**2,002,622 source-text tokens**. Both limits use
exactly this same source text. Transcript lengths are balanced by segment-count
quartile within each show; episode ordering within each stratum uses a stable
hash. The selected IDs and source-token counts are recorded in the JSON result.
Sampling stops after the complete transcript that crosses two million source tokens.

There is **no character target and no character-based tail merge**. Whole original
segments are packed consecutively until the next complete formatted input would
exceed the ceiling. Each transcript resets the buffer. No representative segment
needed splitting. These are sample results, not a full-corpus packing scan.

| Metric | 384 tokens | 512 tokens |
|---|---:|---:|
| Chunks / vectors | 5,717 | 4,238 |
| Padding, including transcript tails | 6.70% | 6.15% |
| Padding, excluding transcript tails | 5.30% | 4.16% |
| Padding tokens | 147,012 | 133,372 |
| Padded input positions | 2,195,328 | 2,169,856 |
| Mean actual formatted tokens per chunk | 358.29 | 480.53 |
| Mean original segments per chunk | 13.38 | 18.05 |
| Median audio duration | 86.75s | 118.19s |
| P95 audio duration | 126.33s | 170.57s |
| Duration exclusions for malformed source timestamps | 16 | 16 |

512 produces **25.87% fewer vectors**, but only
**1.16% fewer padded input positions** for the same corpus.
Overall padding improves by **0.55 percentage points**.
The final chunk of each transcript is approximately half empty at either limit
(47.80% padding at 384; 48.95% at 512).
Thus end-of-transcript padding offsets part of the improvement in nonterminal packing.

Larger chunks cover longer audio spans: the median increases from
86.8s to 118.2s.
These measurements establish granularity, not retrieval quality. They do not
establish an inference speedup: that still requires an Inf2 benchmark. Padded
input positions are a capacity count, not a measurement of FLOPs or elapsed time.

## Variation between shows

| Show | Episodes | Padding 384 | Median duration 384 | Padding 512 | Median duration 512 |
|---|---:|---:|---:|---:|---:|
| affaires-sensibles | 24 | 5.46% | 85.4s | 5.28% | 116.1s |
| concordance-des-temps | 24 | 7.15% | 82.7s | 6.42% | 112.4s |
| le-cours-de-l-histoire | 24 | 6.59% | 86.6s | 5.51% | 118.3s |
| les-nuits-de-france-culture | 24 | 7.04% | 87.2s | 6.47% | 119.9s |
| les-pieds-sur-terre | 23 | 7.53% | 88.7s | 7.31% | 121.3s |
| lsd-la-serie-documentaire | 23 | 6.66% | 92.6s | 5.74% | 127.3s |
| mecaniques-du-journalisme | 23 | 7.07% | 86.1s | 7.74% | 115.8s |
| repliques | 23 | 6.62% | 87.5s | 6.08% | 119.3s |

## Oversized-segment stress check

A separate cohort includes **all 70 episodes containing the 78 audited segments
above 384 tokens**, totalling **1,014,224 source tokens**.
It is intentionally not mixed into the balanced representative result: 59 of
these episodes belong to les-nuits-de-france-culture.

| Metric | 384 tokens | 512 tokens |
|---|---:|---:|
| Original segments split | 78 | 1 |
| Chunks / vectors | 2,961 | 2,192 |
| Padding, including transcript tails | 8.72% | 8.07% |
| Chunks containing fragments | 156 | 2 |
| Duration exclusions | 7 | 4 |

This experimental splitting policy prefers whitespace boundaries and retains
original sequence IDs and all non-whitespace text in order. An irreducibly long
word can fall back to a character boundary. Each fragment's full formatted input
is checked against the ceiling. Fragment timestamps are proportional character-
offset estimates, not ASR-aligned timestamps. At the time of this experiment,
production still failed on oversized segments. The subsequently adopted production
policy retains an oversized segment as one chunk and truncates only its embedding
request, with a log warning. The experiment does not install its splitting policy.

All stress-case text is retained for token and padding metrics. Source timestamp
faults are not repaired: an example is episode 218, segment 480, whose end precedes
its start by 60ms. Chunks containing any backwards-timed piece, or with a negative
overall duration, are excluded only from duration summaries and explicitly listed
in the JSON result. The representative cohort has 16 excluded chunks per limit;
there is no interpolated fragment timing in its reported duration distribution.

## Counting and verification

- Pinned model/tokenizer: `google/embeddinggemma-2` at
  `914f7f89142e33e77833254d9c9b90c3cef7303b`; Tokenizers 0.23.3.
- Chunk input: `title: none | text: ` followed by consecutive stripped
  segment texts joined with a single space; special tokens included exactly once.
- Each candidate combination is retokenized. Stored standalone segment counts
  are used only to identify the stress cohort, not summed to estimate packing.
- Source tokens are counted once per full transcript, without document prefix or
  special tokens, with no truncation. This denominator is independent of the cap.
- Padding is `sum(limit - formatted_input_tokens) / (chunk_count * limit)`.
- Audio span is `last_piece.end - first_piece.start`; it includes timestamp gaps
  and excludes malformed spans described above.
- PostgreSQL used one read-only repeatable-read snapshot beginning
  2026-12-10T17:46:46.388614+00:00. No database writes, production chunker changes,
  model weights, inference, compilation or AWS resources were involved.
- The complete experiment, including selection and metrics, took
  136.97s locally. This is **not** an inference benchmark.

[Aggregate results and fixed episode selection](token-chunking-comparison-2026-12-10.json) ·
[Experimental packer](compare_token_chunking.py)

Per-chunk numeric measurements are retained locally in
`token-chunking-comparison-2026-12-10.csv` (generated CSVs are ignored by Git).
The reproduction command below regenerates that file.

Reproduce with:

```bash
TOKENIZERS_PARALLELISM=false uv run --locked --group test python \
  docs/performance/compare_token_chunking.py \
  --output docs/performance/token-chunking-comparison-2026-12-10.json
```

Validation passed: project Pyright; explicit Pyright for both experiment files;
four deterministic packing tests; and independent CSV reconciliation of chunk
counts, token totals, padding totals and every input's ceiling for both cohorts.
