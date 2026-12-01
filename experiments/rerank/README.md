# Local reranking experiment

Run with the existing model environment and a running catalogue database:

```bash
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 venv/radiofrance/bin/python experiments/rerank/compare.py 'général de Gaulle pendant la guerre'
```

Requires the pinned EmbeddingGemma checkpoint and Qwen/Qwen3-Reranker-0.6B in the
standard Hugging Face cache, plus the database connection settings from `.env`.
The experiment opens read-only database transactions through existing retrieval
code. It changes no service, SQL, index or stored embeddings.

The existing mixed search returns at most 20 episodes through the public MCP API.
This standalone experiment calls its existing SQL and fusion function directly,
with 50 candidates per source and 50 merged episode results. Reranking changes
only the order of these 50 episodes. Inputs include titles and returned evidence
snippets, not whole transcripts. It uses the model card's SentenceTransformers
CrossEncoder interface and its default query instruction, CPU FP32, four threads,
batch size one. No maximum-length truncation is expected for these short snippets;
the configured safety limit is 8,192 tokens.

The measured baseline is query encoding plus retrieval and fusion. The reranked
total adds scoring the same candidates, rather than running an independent search
with different database-cache conditions. Both models receive a warm-up call.
Loading is measured separately; this is a single-query experiment, not a statistical
latency benchmark or a labelled relevance evaluation.

Outputs: `candidates.json`, `results.json` (inputs, revision, scores, ordering and
timings), and `results.md` (all 50 results side by side).

Model documentation: https://huggingface.co/Qwen/Qwen3-Reranker-0.6B

Pass an optional second argument to save a separate experiment:

```bash
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 venv/radiofrance/bin/python experiments/rerank/compare.py 'Comment de Gaulle a-t-il organisé la France libre depuis Londres entre juin 1940 et 1943, et quelles étaient ses relations avec Churchill ?' experiments/rerank/specific-query
```
