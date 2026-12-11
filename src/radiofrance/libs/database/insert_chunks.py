"""Episode-scoped chunk selection and atomic publication."""

from importlib.resources import files
from typing import TypedDict

from psycopg2.extensions import STATUS_READY, connection as Connection

from radiofrance.libs.radiofrance.types import TranscriptSegment


class ChunkRecord(TypedDict):
    """A chunk's segment bounds and timestamps, numbered in list order."""

    start_seq: int
    end_seq: int
    start_time: float
    end_time: float


def _sql(name: str) -> str:
    """Load a checked-in, parameterized statement from this package."""
    return files('radiofrance.libs.database').joinpath('sql', f'{name}.sql').read_text(encoding='utf-8')


def find_episodes_needing_chunks(connection: Connection, run_id: int, show: str,
                                  *, after_episode_id: int = 0, limit: int = 100) -> list[int]:
    """Return one ordered page of selected non-empty transcripts without any existing chunk set.

    The caller owns the read transaction. Pass the last episode ID as the next
    page's cursor; committed chunk sets are excluded on subsequent selections.
    """
    if limit < 1 or after_episode_id < 0:
        raise ValueError('limit must be positive and after_episode_id nonnegative')
    with connection.cursor() as cursor:
        cursor.execute(_sql('find_episodes_needing_chunks'), (run_id, show, after_episode_id, limit))
        return [int(row[0]) for row in cursor.fetchall()]


def insert_chunk_set(connection: Connection, run_id: int, episode_id: int, strategy_id: int,
                   chunks: list[ChunkRecord], *, segment_token_counts: list[int] | None = None) -> bool:
    """Atomically publish a complete chunk set; return False if it already exists.

    The connection must be idle: this operation owns its transaction and must not
    accidentally commit a caller's unrelated work. Database errors roll back the
    set, its chunks and supplied segment token counts. Counts use the frozen run
    model and must cover every original segment in sequence. Existing sets are immutable and never overwritten.
    """
    if connection.status != STATUS_READY:
        raise ValueError('insert_chunk_set requires an idle connection')
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(_sql('insert_chunk_set'), (episode_id, strategy_id, len(chunks), run_id, run_id, episode_id))
            if cursor.fetchone() is None:
                # An existing set is a valid no-op only for an episode in this run.
                cursor.execute(_sql('chunk_set_in_run'), (run_id, episode_id))
                if cursor.fetchone() is None:
                    raise ValueError('episode is not in the run or its transcript is empty')
                return False
            if segment_token_counts is not None:
                cursor.execute(_sql('select_segment_token_count_context'), (run_id, episode_id, strategy_id))
                context = cursor.fetchone()
                if context is None or context[1] != len(segment_token_counts):
                    raise ValueError('Segment token counts must cover the complete transcript for the run model')
                cursor.execute(_sql('insert_segment_token_counts'),
                               (episode_id, context[0], segment_token_counts))
            statement = _sql('insert_chunk')
            for number, chunk in enumerate(chunks):
                cursor.execute(statement, (episode_id, strategy_id, number, chunk['start_seq'], chunk['end_seq'],
                                           chunk['start_time'], chunk['end_time']))
    return True


def chunking_strategy(connection: Connection, run_id: int, show: str) -> tuple[int, dict[str, object]]:
    """Read the configured strategy for a show selected in this run."""
    with connection.cursor() as cursor:
        cursor.execute(_sql('select_chunking_context'), (run_id, show))
        row = cursor.fetchone()
        if row is None:
            raise ValueError('Show or chunking strategy is not selected in this run')
        return int(row[0]), dict(row[1])


def select_transcript_segments(connection: Connection, run_id: int, show: str,
                               episode_id: int) -> list[TranscriptSegment]:
    """Read a selected complete transcript in original segment order.

    Fail if the stored segment count or numbering is inconsistent; the caller
    owns the read transaction and should end it before writing the chunk set.
    """
    with connection.cursor() as cursor:
        cursor.execute(_sql('select_transcript_segments'), (run_id, episode_id, show))
        rows = cursor.fetchall()
        if not rows or rows[0][0] <= 0 or len(rows) != rows[0][0]:
            raise ValueError('Selected transcript has missing or inconsistent segments')
        if any(row[1] != index for index, row in enumerate(rows)):
            raise ValueError('Selected transcript segment numbering is inconsistent')
        return [{'start': row[2], 'end': row[3], 'speaker': row[4], 'text': row[5]} for row in rows]
