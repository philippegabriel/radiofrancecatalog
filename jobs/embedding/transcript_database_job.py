"""Generate run-selected transcript embeddings and commit complete episode sets."""

import argparse
from contextlib import closing
from pathlib import Path
from typing import Protocol

import psycopg2

from embedding.transcript_embedding import (DIMENSIONS, DOCUMENT_PREFIX, MAX_TOKENS, MODEL_ID,
    MODEL_REVISION, QUERY_PREFIX, SentenceEncoder, cached_snapshot, default_model_cache, verify_model)
from radiofrance.libs.database.insert_chunks import chunking_strategy
from radiofrance.libs.database.insert_transcript_embeddings import (EmbeddingIdentity, find_episodes_needing_embeddings,
    insert_embedding_set, register_run_model, select_embedding_texts)


class Encoder(Protocol):
    """Encode document texts into normalized vectors."""
    def encode(self, texts: list[str]) -> list[list[float]]: ...


def model_identity() -> EmbeddingIdentity:
    """Describe the vector-compatible model and document/query formatting."""
    return {'model_id': MODEL_ID, 'revision': MODEL_REVISION, 'precision': 'float32',
            'dimensions': DIMENSIONS, 'normalized': True, 'document_prefix': DOCUMENT_PREFIX,
            'query_prefix': QUERY_PREFIX, 'max_tokens': MAX_TOKENS}


def embed_episodes(run_id: int, show: str, cache: Path, dsn: str = '', *, batch_size: int = 1,
                   threads: int = 4, page_size: int = 100, encoder: Encoder | None = None) -> int:
    """Embed selected missing chunk sets; commit each episode in one transaction.

    Load the model at most once and only when text requires encoding. Runtime
    thread and batch choices do not affect the registered compatibility identity.
    Compatible legacy configuration rows are reused when deciding what is missing.
    """
    if batch_size < 1 or threads < 1 or page_size < 1:
        raise ValueError('Batch size, thread count and page size must be positive')
    identity = model_identity()
    processed = 0
    after = 0
    with closing(psycopg2.connect(dsn, connect_timeout=10)) as connection:
        strategy, _ = chunking_strategy(connection, run_id, show)
        connection.rollback()
        model_id, run_strategy = register_run_model(connection, run_id, identity)
        if strategy != run_strategy:
            raise ValueError('Run chunking strategy changed')
        while True:
            episodes = find_episodes_needing_embeddings(connection, run_id, show, strategy, identity,
                                                        after_episode_id=after, limit=page_size)
            connection.rollback()
            if not episodes:
                break
            for episode_id in episodes:
                texts = select_embedding_texts(connection, run_id, show, episode_id, strategy)
                connection.rollback()
                vectors: list[list[float]] = []
                if texts and encoder is None:
                    verify_model(cache)
                    encoder = SentenceEncoder(cached_snapshot(cache), batch_size, threads)
                if encoder is not None:
                    for offset in range(0, len(texts), batch_size):
                        vectors.extend(encoder.encode(texts[offset:offset + batch_size]))
                insert_embedding_set(connection, run_id, show, episode_id, strategy, model_id, identity, vectors)
                processed += 1
                print(f'Embedded episode {episode_id}: {len(vectors)} chunks', flush=True)
                after = episode_id
    print(f'Episodes embedded for {show}: {processed}', flush=True)
    return processed


def main() -> None:
    """Run the offline encoder using libpq environment and the local model cache."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database-run-id', type=int, required=True)
    parser.add_argument('--show', required=True)
    parser.add_argument('--batch-size', type=int, default=1)
    parser.add_argument('--threads', type=int, default=4)
    args = parser.parse_args()
    embed_episodes(args.database_run_id, args.show, default_model_cache(), batch_size=args.batch_size, threads=args.threads)


if __name__ == '__main__':
    main()
