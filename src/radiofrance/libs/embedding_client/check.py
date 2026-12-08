"""Smoke-test the configured Triton service without database access or local weights."""

import asyncio
import logging

from radiofrance.libs.embedding_client.client import TritonEmbeddingClient
from radiofrance.libs.radiofrance.embedding_config import load_embedding_config


async def check() -> None:
    """Validate the server profile and encode two documents through its gRPC endpoint."""
    identity = load_embedding_config()
    texts = [identity['document_prefix'] + text for text in (
        'Le général de Gaulle pendant la guerre.', 'Les archives de la Résistance française.')]
    async with TritonEmbeddingClient(identity) as client:
        vectors = await client.encode_formatted(texts)
        print(f'Validated {len(vectors)} normalized FP32 vectors of {identity["dimensions"]} dimensions; '
              f'server maximum batch size: {client.max_batch_size}')


def main() -> None:
    """Run one smoke test; propagate service, identity and inference failures."""
    logging.basicConfig(level=logging.INFO)
    asyncio.run(check())


if __name__ == '__main__':
    main()
