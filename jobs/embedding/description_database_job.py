"""Generate and commit description embeddings for the selected processing run."""

import argparse
from contextlib import closing
from pathlib import Path
from typing import Protocol

import psycopg2

from embedding.description_embedding import TEMPLATE
from embedding.transcript_embedding import (DIMENSIONS, MAX_TOKENS, MODEL_ID, MODEL_REVISION, QUERY_PREFIX,
    SentenceEncoder, cached_snapshot, default_model_cache, verify_model)
from radiofrance.libs.database.insert_description_embeddings import (DescriptionIdentity,
    find_episodes_needing_descriptions, insert_description_embedding, register_description_model,
    validate_description_run)


class Encoder(Protocol):
    """Encode explicitly formatted description documents."""
    def encode_formatted(self, formatted: list[str]) -> list[list[float]]: ...


def model_identity() -> DescriptionIdentity:
    """Identify the base model and description-specific document formatting."""
    return {'model_id': MODEL_ID, 'revision': MODEL_REVISION, 'precision': 'float32',
            'dimensions': DIMENSIONS, 'normalized': True, 'document_template': TEMPLATE,
            'query_prefix': QUERY_PREFIX, 'max_tokens': MAX_TOKENS}


def embed_descriptions(run_id: int, show: str, cache: Path, dsn: str = '', *, batch_size: int = 4,
                       threads: int = 4, page_size: int = 100, encoder: Encoder | None = None) -> int:
    """Embed selected nonblank descriptions and commit each result independently.

    Existing compatible vectors with matching text are reused. Changed text is
    checked again at publication, so concurrent updates cannot commit stale vectors.
    Load the model once only when work exists; errors propagate for manual restart.
    """
    if batch_size < 1 or threads < 1 or page_size < 1:
        raise ValueError('Batch size, thread count and page size must be positive')
    identity = model_identity()
    after = 0
    processed = 0
    with closing(psycopg2.connect(dsn, connect_timeout=10)) as connection:
        validate_description_run(connection, run_id, show, identity)
        connection.rollback()
        model_id = register_description_model(connection, identity)
        while True:
            pending = find_episodes_needing_descriptions(connection, run_id, show, identity,
                                                          after_episode_id=after, limit=page_size)
            connection.rollback()
            if not pending:
                break
            for offset in range(0, len(pending), batch_size):
                batch = pending[offset:offset + batch_size]
                documents = [TEMPLATE.format(title=(item['title'] or '').strip() or 'none',
                                             description=item['description'].strip()) for item in batch]
                if encoder is None:
                    verify_model(cache)
                    encoder = SentenceEncoder(cached_snapshot(cache), batch_size, threads)
                vectors = encoder.encode_formatted(documents)
                if len(vectors) != len(batch):
                    raise ValueError('Encoder returned the wrong number of description vectors')
                for item, vector in zip(batch, vectors, strict=True):
                    insert_description_embedding(connection, run_id, show, item, model_id, identity, vector)
                    processed += 1
                    after = item['episode_id']
                    print(f"Embedded description for episode {after}", flush=True)
    print(f'Descriptions embedded for {show}: {processed}', flush=True)
    return processed


def main() -> None:
    """Run description embedding using the local model cache and libpq settings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database-run-id', type=int, required=True)
    parser.add_argument('--show', required=True)
    parser.add_argument('--batch-size', type=int, default=4)
    parser.add_argument('--threads', type=int, default=4)
    args = parser.parse_args()
    embed_descriptions(args.database_run_id, args.show, default_model_cache(),
                       batch_size=args.batch_size, threads=args.threads)


if __name__ == '__main__':
    main()
