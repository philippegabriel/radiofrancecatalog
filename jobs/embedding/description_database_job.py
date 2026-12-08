"""Generate and commit description embeddings for the selected processing run."""

import argparse
import asyncio
from contextlib import AsyncExitStack, closing
from typing import Protocol

import psycopg2

from radiofrance.libs.embedding_client.client import TritonEmbeddingClient
from radiofrance.libs.radiofrance.embedding_config import EmbeddingIdentity, load_embedding_config
from radiofrance.libs.database.insert_transcript_embeddings import read_run_model
from radiofrance.libs.database.insert_description_embeddings import (DescriptionIdentity,
    find_episodes_needing_descriptions, insert_description_embedding, register_description_model)


TEMPLATE = 'title: {title} | text: {description}'


class Encoder(Protocol):
    """Encode explicitly formatted description documents."""
    async def encode_formatted(self, formatted: list[str], /) -> list[list[float]]: ...


def model_identity(base: EmbeddingIdentity | None = None) -> DescriptionIdentity:
    """Identify the base model and description-specific document formatting."""
    base = base if base is not None else load_embedding_config()
    return {'model_id': base['model_id'], 'revision': base['revision'], 'precision': base['precision'],
            'dimensions': base['dimensions'], 'normalized': base['normalized'], 'document_template': TEMPLATE,
            'query_prefix': base['query_prefix'], 'max_tokens': base['max_tokens']}


async def embed_descriptions(run_id: int, show: str, dsn: str = '', *,
                             page_size: int = 100, encoder: Encoder | None = None) -> int:
    """Embed selected nonblank descriptions and commit each result independently.

    Existing compatible vectors with matching text are reused. Changed text is
    checked again at publication, so concurrent updates cannot commit stale vectors.
    Read the model frozen on run creation; transcript embedding need not have run.
    Connect to Triton only when work exists; errors propagate for manual restart.
    Each bounded page is encoded concurrently; commit each result independently.
    A failed page is redone on restart; earlier pages remain committed.
    """
    if page_size < 1:
        raise ValueError('Page size must be positive')
    after = 0
    processed = 0
    async with AsyncExitStack() as stack:
        connection = stack.enter_context(closing(psycopg2.connect(dsn, connect_timeout=10)))
        _, _, base = read_run_model(connection, run_id, show)
        identity = model_identity(base)
        connection.rollback()
        model_id = register_description_model(connection, identity)
        while True:
            pending = find_episodes_needing_descriptions(connection, run_id, show, identity,
                                                          after_episode_id=after, limit=page_size)
            connection.rollback()
            if not pending:
                break
            documents = [TEMPLATE.format(title=(item['title'] or '').strip() or 'none',
                                         description=item['description'].strip()) for item in pending]
            if encoder is None:
                encoder = await stack.enter_async_context(TritonEmbeddingClient(base))
            vectors = await encoder.encode_formatted(documents)
            if len(vectors) != len(pending):
                raise ValueError('Encoder returned the wrong number of description vectors')
            for item, vector in zip(pending, vectors, strict=True):
                insert_description_embedding(connection, run_id, show, item, model_id, identity, vector)
                processed += 1
                after = item['episode_id']
                print(f"Embedded description for episode {after}", flush=True)
    print(f'Descriptions embedded for {show}: {processed}', flush=True)
    return processed


def main() -> None:
    """Run description embedding through Triton using native libpq settings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database-run-id', type=int, required=True)
    parser.add_argument('--show', required=True)
    parser.add_argument('--page-size', type=int, default=100)
    args = parser.parse_args()
    asyncio.run(embed_descriptions(args.database_run_id, args.show, page_size=args.page_size))


if __name__ == '__main__':
    main()
