"""Generate run-selected transcript embeddings and commit complete episode sets."""

import argparse
import asyncio
from contextlib import AsyncExitStack, closing
from typing import Protocol

import psycopg2

from radiofrance.libs.embedding_client.client import TritonEmbeddingClient
from radiofrance.libs.radiofrance.embedding_config import load_embedding_config
from radiofrance.libs.database.insert_chunks import chunking_strategy
from radiofrance.libs.database.insert_transcript_embeddings import (EmbeddingIdentity, find_episodes_needing_embeddings,
    insert_embedding_set, read_run_model, select_embedding_texts)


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
    file or replace the run model. Compatible legacy vectors are reused.
    """
    if page_size < 1:
        raise ValueError('Page size must be positive')
    processed = 0
    after = 0
    async with AsyncExitStack() as stack:
        connection = stack.enter_context(closing(psycopg2.connect(dsn, connect_timeout=10)))
        strategy, _ = chunking_strategy(connection, run_id, show)
        connection.rollback()
        model_id, run_strategy, identity = read_run_model(connection, run_id, show)
        connection.rollback()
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
                if texts:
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
