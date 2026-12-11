"""Generate run-selected transcript embeddings and commit complete episode sets."""

import argparse
import asyncio
import logging
from contextlib import AsyncExitStack, closing
from typing import Protocol

import psycopg2

from radiofrance.libs.embedding_client.client import TritonEmbeddingClient
from radiofrance.libs.radiofrance.embedding_config import load_embedding_config
from radiofrance.libs.database.insert_transcript_embeddings import (EmbeddingIdentity, find_episodes_needing_embeddings,
    insert_embedding_set, read_run_model, select_embedding_texts, select_embedding_chunk_bounds)
from chunking.strategy import validate_token_strategy
from radiofrance.libs.embedding_model.tokenizer import document_token_counter, truncate_document


class Encoder(Protocol):
    """Encode document texts into normalized vectors."""
    async def encode_formatted(self, texts: list[str], /) -> list[list[float]]: ...


def model_identity() -> EmbeddingIdentity:
    """Describe the vector-compatible model and document/query formatting."""
    return load_embedding_config()


async def embed_episodes(run_id: int, show: str, dsn: str = '', *,
                        page_size: int = 100, encoder: Encoder | None = None) -> int:
    """Embed selected missing chunk sets; commit each episode in one transaction.

    Open one Triton connection only when text needs encoding. Format documents
    with the run prefix, submit bounded asynchronous requests and retain their
    order. No partial episode is committed and inference is never retried.
    Read model settings frozen when this run was created; never reread the config
    file or replace the run model. Reuse compatible vectors across chunking strategies,
    retaining their original chunk boundaries. Each episode has one chunk set;
    missing vectors use it, not the new-run strategy. Load
    only the cached tokenizer locally. An oversized singleton is truncated at a
    word boundary for this request and logged; no truncation record is stored.
    """
    if page_size < 1:
        raise ValueError('Page size must be positive')
    processed = 0
    after = 0
    async with AsyncExitStack() as stack:
        connection = stack.enter_context(closing(psycopg2.connect(dsn, connect_timeout=10)))
        model_id, _, identity = read_run_model(connection, run_id, show)
        connection.rollback()
        count_tokens = None
        while True:
            episodes = find_episodes_needing_embeddings(connection, run_id, show,
                                                        after_episode_id=after, limit=page_size)
            connection.rollback()
            if not episodes:
                break
            for pending in episodes:
                episode_id, strategy = pending['episode_id'], pending['strategy_id']
                configuration = pending['configuration']
                token_strategy = (validate_token_strategy(configuration)
                                  if configuration.get('name') == 'segment-tokens'
                                  and configuration.get('version') == 2 else None)
                limit = min(token_strategy['max_tokens'], identity['max_tokens']) if token_strategy else identity['max_tokens']
                texts = select_embedding_texts(connection, run_id, show, episode_id, strategy)
                connection.rollback()
                vectors: list[list[float]] = []
                if texts:
                    if count_tokens is None:
                        count_tokens = document_token_counter({'tokenizer_model_id': identity['model_id'],
                            'tokenizer_revision': identity['revision'], 'document_prefix': identity['document_prefix']})
                    bounds = None
                    for index, text in enumerate(texts):
                        original = count_tokens(text)
                        if original <= limit:
                            continue
                        if token_strategy is None:
                            raise ValueError(f'Episode {episode_id}, chunk {index}: {original} tokens exceeds model limit {limit}')
                        if bounds is None:
                            bounds = select_embedding_chunk_bounds(connection, episode_id, strategy)
                            connection.rollback()
                        if (len(bounds) != len(texts) or bounds[index][0] != index
                                or bounds[index][1] != bounds[index][2]):
                            raise ValueError('Only an oversized singleton segment may be truncated')
                        texts[index] = truncate_document(text, limit, count_tokens)
                        retained = count_tokens(texts[index])
                        logging.getLogger(__name__).warning(
                            'TRUNCATED_SEGMENT episode=%s segment=%s tokens=%s -> %s limit=%s; '
                            'original transcript unchanged', episode_id, bounds[index][1],
                            original, retained, limit)
                    if encoder is None:
                        encoder = await stack.enter_async_context(TritonEmbeddingClient(identity))
                    documents = [identity['document_prefix'] + text for text in texts]
                    vectors = await encoder.encode_formatted(documents)
                insert_embedding_set(connection, run_id, show, episode_id, strategy, model_id, identity, vectors)
                processed += 1
                print(f'Embedded episode {episode_id}: {len(vectors)} chunks', flush=True)
                after = episode_id
    print(f'Episodes embedded for {show}: {processed}', flush=True)
    return processed


def main() -> None:
    """Run Triton transcript inference using the native libpq environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database-run-id', type=int, required=True)
    parser.add_argument('--show', required=True)
    parser.add_argument('--page-size', type=int, default=100)
    args = parser.parse_args()
    asyncio.run(embed_episodes(args.database_run_id, args.show, page_size=args.page_size))


if __name__ == '__main__':
    main()
