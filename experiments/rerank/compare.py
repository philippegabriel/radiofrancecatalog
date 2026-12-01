"""Compare unchanged mixed retrieval with Qwen reranking of its top 50 episodes."""
import gc
import importlib
import json
import os
from pathlib import Path
import shlex
import sys
from time import perf_counter
from typing import TypedDict, cast

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'mcp'))
sys.path.insert(0, str(ROOT / 'src'))
from retrieval import Corpus, CorpusHit, ModelFilter, Retrieval, SearchHit, combine_hits
from radiofrance.jobs.embedding import (
    DIMENSIONS, DOCUMENT_PREFIX, MODEL_ID, MODEL_REVISION, QUERY_PREFIX,
    SentenceEncoder, cached_snapshot, default_model_cache,
)


class Timings(TypedDict):
    embedding_model_load: float
    query_encoding: float
    database_search_and_fusion: float
    reranker_load: float
    reranking: float
    without_reranking: float
    with_reranking: float


def main() -> None:
    """Read the local DB and cached models; write reproducible JSON and comparison tables."""
    query = sys.argv[1] if len(sys.argv) > 1 else 'général de Gaulle pendant la guerre'
    output = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).parent
    output.mkdir(parents=True, exist_ok=True)
    settings: dict[str, str] = {}
    for line in (ROOT / '.env').read_text().splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            parts = shlex.split(value)
            settings[key.strip()] = parts[0] if parts else ''
    os.environ.update(PGHOST='127.0.0.1', PGPORT=settings.get('RF_DATABASE_PORT', '55432'),
                      PGDATABASE='radiofrance', PGUSER='radiofrance',
                      PGPASSWORD=settings.get('RF_DATABASE_PASSWORD', 'radiofrance-dev'))
    started = perf_counter()
    encoder = SentenceEncoder(cached_snapshot(default_model_cache()), batch_size=1, threads=4)
    load = perf_counter() - started
    # Warm the encoder so model initialization is distinct from query latency.
    encoder.encode_formatted([QUERY_PREFIX + 'test'])
    started = perf_counter()
    vector = encoder.encode_formatted([QUERY_PREFIX + query])[0]
    encoding = perf_counter() - started
    retrieval = Retrieval(encoder)
    started = perf_counter()
    ranked: list[tuple[Corpus, list[CorpusHit]]] = []
    for corpus in cast(list[Corpus], ['transcripts', 'descriptions']):
        configuration: ModelFilter = {
            'model_id': MODEL_ID, 'revision': MODEL_REVISION, 'precision': 'float32',
            'dimensions': DIMENSIONS, 'normalized': True, 'query_prefix': QUERY_PREFIX,
        }
        if corpus == 'transcripts':
            configuration['document_prefix'] = DOCUMENT_PREFIX
        else:
            configuration['document_template'] = 'title: {title} | text: {description}'
        print(f'Searching {corpus}', flush=True)
        rows = retrieval.rows(corpus + '.sql', {
            'vector': json.dumps(vector), 'configuration': json.dumps(configuration),
            'show': None, 'date_from': None, 'date_until': None, 'limit': 50,
        })
        ranked.append((corpus, cast(list[CorpusHit], rows)))
    hits = combine_hits(ranked, 50, mixed=True)
    search = perf_counter() - started
    (output / 'candidates.json').write_text(json.dumps(hits, ensure_ascii=False, indent=2))
    # Score exactly the title and snippets returned by the current retrieval SQL.
    documents = [f"Title: {hit['title'] or ''}\n" + '\n'.join(
        f"{e['source']}: {e['text']}" for e in hit['evidence']) for hit in hits]
    del retrieval, encoder
    gc.collect()
    st = importlib.import_module('sentence_transformers')
    torch = importlib.import_module('torch')
    torch.set_num_threads(4)
    snapshot = next((Path.home() / '.cache/huggingface/hub/models--Qwen--Qwen3-Reranker-0.6B/snapshots').iterdir())
    print('Loading offline reranker on CPU FP32', flush=True)
    started = perf_counter()
    model = st.CrossEncoder(str(snapshot), device='cpu', local_files_only=True,
                            model_kwargs={'dtype': torch.float32}, max_length=8192)
    rerank_load = perf_counter() - started
    model.predict([(query, 'Unrelated warm-up passage.')], batch_size=1)
    print('Reranking 50 candidates', flush=True)
    started = perf_counter()
    scores = [float(score) for score in model.predict(
        [(query, document) for document in documents], batch_size=1, show_progress_bar=True)]
    rerank = perf_counter() - started
    order = sorted(range(len(hits)), key=lambda i: -scores[i])
    timings: Timings = {
        'embedding_model_load': load, 'query_encoding': encoding,
        'database_search_and_fusion': search, 'reranker_load': rerank_load,
        'reranking': rerank, 'without_reranking': encoding + search,
        'with_reranking': encoding + search + rerank,
    }
    (output / 'results.json').write_text(json.dumps({
        'query': query, 'reranker_revision': snapshot.name, 'threads': 4,
        'precision': 'float32', 'batch_size': 1, 'max_length': 8192,
        'timings_seconds': timings, 'candidates': hits, 'scores': scores,
        'reranked_original_indices': order,
    }, ensure_ascii=False, indent=2))
    def label(hit: SearchHit) -> str:
        """Escape table cells and retain a source link when available."""
        title = (hit['title'] or hit['episode_id']).replace('|', '\\|').replace('\n', ' ')
        return f"[{title}]({hit['web_url']})" if hit['web_url'] else title
    lines = ['# Reranking experiment', '', f'Query: **{query}**', '',
             '| Timing (seconds) | Without reranking | With reranking |',
             '|---|---:|---:|',
             f'| Query, models already loaded | {encoding + search:.2f} | {encoding + search + rerank:.2f} |',
             f'| Reranking alone | — | {rerank:.2f} |', '',
             f'Query encoding: {encoding:.2f}s; database retrieval and fusion: {search:.2f}s. '
             f'Model loading excluded: embedding {load:.2f}s, reranker {rerank_load:.2f}s.', '',
             'CPU FP32, 4 threads, batch size 1. One measured query after encoder/model warm-up. '
             'Both columns share the same database retrieval; this isolates the reranking overhead. '
             'Baseline is existing transcript/description reciprocal-rank fusion, 50 hits per source, '
             'merged to 50 episodes. Reranker sees titles plus returned evidence snippets '
             '(transcripts are capped at 1,500 characters by existing SQL). '
             'Scores are Qwen logit differences, not cosine similarities or probabilities. '
             'This is a ranking inspection, not a labelled relevance evaluation.', '',
             '| Rank | Without reranking | With reranking | Original rank | Qwen score |',
             '|---:|---|---|---:|---:|']
    for rank, index in enumerate(order, 1):
        lines.append(f'| {rank} | {label(hits[rank-1])} | {label(hits[index])} | {index+1} | {scores[index]:.3f} |')
    (output / 'results.md').write_text('\n'.join(lines) + '\n')
    print(json.dumps(timings, indent=2), flush=True)


if __name__ == '__main__':
    main()
