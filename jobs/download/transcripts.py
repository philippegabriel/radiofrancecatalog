"""Acquire selected episode transcripts and commit each successful check."""

import argparse
from contextlib import closing
import time

import psycopg2

from download.fetch_transcripts import aod_uuid, fetch_transcript
from radiofrance.libs.database.insert_episodes import episode_run_context
from radiofrance.libs.database.insert_transcripts import find_episodes_needing_transcripts, insert_transcript
from radiofrance.libs.radiofrance.transcript_json import validate_segments


def download_transcripts(run_id: int, show: str, dsn: str = '', delay: float = 1.0, page_size: int = 100) -> int:
    """Fetch pending run/show transcripts; return the number of successful checks.

    A 404 and a successful empty response are recorded as empty. Network, HTTP
    and invalid response errors propagate without marking the episode checked.
    Each check commits independently; a manually started new run resumes work.
    """
    if delay < 0 or page_size < 1:
        raise ValueError('Delay must be nonnegative and page size positive')
    processed = 0
    after = 0
    with closing(psycopg2.connect(dsn, connect_timeout=10)) as connection:
        episode_run_context(connection, run_id, show)
        connection.rollback()
        while True:
            pending = find_episodes_needing_transcripts(connection, run_id, show,
                                                         after_episode_id=after, limit=page_size)
            connection.rollback()
            if not pending:
                break
            for episode in pending:
                if processed and delay:
                    time.sleep(delay)
                transcript = fetch_transcript(aod_uuid(episode['external_id']))
                segments = [] if transcript is None else validate_segments(transcript)
                if insert_transcript(connection, run_id, show, episode['episode_id'], segments):
                    processed += 1
                    print(f"Checked {episode['external_id']}: {len(segments)} segments", flush=True)
                after = episode['episode_id']
    print(f'Transcripts checked for {show}: {processed}', flush=True)
    return processed


def main() -> None:
    """Run transcript acquisition with PostgreSQL libpq environment settings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database-run-id', type=int, required=True)
    parser.add_argument('--show', required=True)
    parser.add_argument('--delay', type=float, default=1.0)
    args = parser.parse_args()
    download_transcripts(args.database_run_id, args.show, delay=args.delay)


if __name__ == '__main__':
    main()
