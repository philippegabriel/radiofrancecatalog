"""Read pending transcript checks and publish results atomically."""

from importlib.resources import files
from typing import TypedDict

from psycopg2.extensions import STATUS_READY, connection as Connection

from radiofrance.libs.radiofrance.types import TranscriptSegment


class PendingTranscript(TypedDict):
    episode_id: int
    external_id: str


def _sql(name: str) -> str:
    return files('radiofrance.libs.database').joinpath('sql', f'{name}.sql').read_text(encoding='utf-8')


def find_episodes_needing_transcripts(connection: Connection, run_id: int, show: str,
                                      *, after_episode_id: int = 0, limit: int = 100) -> list[PendingTranscript]:
    """Read one ordered page of unchecked episodes selected in the run and show.

    The caller owns the read transaction; release it before making HTTP calls.
    Empty but successfully checked transcripts are not automatically rechecked.
    """
    if after_episode_id < 0 or limit < 1:
        raise ValueError('limit must be positive and after_episode_id nonnegative')
    with connection.cursor() as cursor:
        cursor.execute(_sql('find_episodes_needing_transcripts'), (run_id, show, after_episode_id, limit))
        return [{'episode_id': row[0], 'external_id': row[1]} for row in cursor.fetchall()]


def insert_transcript(connection: Connection, run_id: int, show: str, episode_id: int,
                      segments: list[TranscriptSegment]) -> bool:
    """Commit a successful check and every segment together on an idle connection.

    Return False if another worker already checked the episode. A nonempty
    transcript is immutable, and a previously successful empty check is retained.
    A failure rolls back both the check and all segments.
    """
    if connection.status != STATUS_READY:
        raise ValueError('insert_transcript requires an idle connection')
    with connection, connection.cursor() as cursor:
        cursor.execute(_sql('insert_transcript'), (len(segments), run_id, episode_id, show))
        if cursor.fetchone() is None:
            cursor.execute(_sql('select_transcripts'), (run_id, episode_id, show))
            if cursor.fetchone() is None:
                raise ValueError('Episode is not selected in this run and show')
            return False
        statement = _sql('insert_transcript_segment')
        for seq, segment in enumerate(segments):
            cursor.execute(statement, (episode_id, seq, segment['start'], segment['end'],
                                       segment.get('speaker'), segment['text']))
    return True
