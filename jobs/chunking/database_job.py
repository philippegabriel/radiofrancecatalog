"""Create complete chunk sets for the selected database run and show."""

import argparse
from contextlib import closing

import psycopg2

from chunking.chunk_json_to_csv import make_chunks
from chunking.strategy import validate_token_strategy
from radiofrance.libs.embedding_model.tokenizer import document_token_counter
from radiofrance.libs.database.insert_chunks import (ChunkRecord, chunking_strategy,
    find_episodes_needing_chunks, insert_chunk_set, select_transcript_segments)


def chunk_episodes(run_id: int, show: str, dsn: str = '', page_size: int = 100) -> int:
    """Chunk selected transcripts and commit each episode's complete set atomically.

    Read bounded pages and release each read transaction before processing. A
    failed episode is left incomplete; another pipeline run skips completed sets.
    Token-only version-2 chunks isolate oversized original segments. The embedding
    stage bounds their input without changing transcript text or chunk references.
    All segments remain whole and in original order.
    Standalone token counts for every original segment commit with the new set.
    Existing sets are reused regardless of the new-run strategy; boundaries are not replaced.
    """
    if page_size < 1:
        raise ValueError('Page size must be positive')
    processed = 0
    after = 0
    with closing(psycopg2.connect(dsn, connect_timeout=10)) as connection:
        strategy, configuration = chunking_strategy(connection, run_id, show)
        connection.rollback()
        settings = validate_token_strategy(configuration)
        count_tokens = None
        while True:
            episode_ids = find_episodes_needing_chunks(connection, run_id, show,
                                                       after_episode_id=after, limit=page_size)
            connection.rollback()
            if not episode_ids:
                break
            if count_tokens is None:
                count_tokens = document_token_counter(settings)
            for episode_id in episode_ids:
                segments = select_transcript_segments(connection, run_id, show, episode_id)
                connection.rollback()
                segment_token_counts = [count_tokens(segment['text'].strip()) for segment in segments]
                chunks: list[ChunkRecord] = []
                for chunk in make_chunks(segments, count_tokens=count_tokens,
                        max_tokens=settings['max_tokens'], episode_id=episode_id, oversized_policy='singleton'):
                    record: ChunkRecord = {'start_seq': chunk[0][0], 'end_seq': chunk[-1][0],
                        'start_time': chunk[0][1]['start'], 'end_time': chunk[-1][1]['end']}
                    chunks.append(record)
                if insert_chunk_set(connection, run_id, episode_id, strategy, chunks,
                                    segment_token_counts=segment_token_counts):
                    processed += 1
                    print(f'Chunked episode {episode_id}: {len(chunks)} chunks', flush=True)
                after = episode_id
    print(f'Episodes chunked for {show}: {processed}', flush=True)
    return processed


def main() -> None:
    """Run chunking using the application database's libpq connection settings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database-run-id', type=int, required=True)
    parser.add_argument('--show', required=True)
    args = parser.parse_args()
    chunk_episodes(args.database_run_id, args.show)


if __name__ == '__main__':
    main()
