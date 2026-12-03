"""Episode-scoped chunk selection and atomic publication."""

from importlib.resources import files
from typing import TypedDict

from psycopg2.extensions import STATUS_READY, connection as Connection


class ChunkRecord(TypedDict):
    """A chunk's segment bounds and timestamps, numbered in list order."""

    start_seq: int
    end_seq: int
    start_time: float
    end_time: float


def _sql(name: str) -> str:
    """Load a checked-in, parameterized statement from this package."""
    return files('radiofrance.libs.database').joinpath('sql', f'{name}.sql').read_text(encoding='utf-8')


def find_episodes_needing_chunks(connection: Connection, run_id: int, strategy_id: int,
                                  *, after_episode_id: int = 0, limit: int = 100) -> list[int]:
    """Return one ordered page of selected non-empty transcripts missing this strategy.

    The caller owns the read transaction. Pass the last episode ID as the next
    page's cursor; committed chunk sets are excluded on subsequent selections.
    """
    if limit < 1 or after_episode_id < 0:
        raise ValueError('limit must be positive and after_episode_id nonnegative')
    with connection.cursor() as cursor:
        cursor.execute(_sql('find_episodes_needing_chunks'), (run_id, after_episode_id, strategy_id, limit))
        return [int(row[0]) for row in cursor.fetchall()]


def insert_chunk_set(connection: Connection, run_id: int, episode_id: int, strategy_id: int,
                   chunks: list[ChunkRecord]) -> bool:
    """Atomically publish a complete chunk set; return False if it already exists.

    The connection must be idle: this operation owns its transaction and must not
    accidentally commit a caller's unrelated work. Database errors roll back the
    set and all of its chunks. Existing sets are immutable and never overwritten.
    """
    if connection.status != STATUS_READY:
        raise ValueError('insert_chunk_set requires an idle connection')
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(_sql('insert_chunk_set'), (episode_id, strategy_id, len(chunks), run_id, run_id, episode_id))
            if cursor.fetchone() is None:
                # An existing set is a valid no-op only for an episode in this run.
                cursor.execute(_sql('chunk_set_in_run'), (run_id, episode_id, strategy_id))
                if cursor.fetchone() is None:
                    raise ValueError('episode is not in the run or its transcript is empty')
                return False
            statement = _sql('insert_chunk')
            for number, chunk in enumerate(chunks):
                cursor.execute(statement, (episode_id, strategy_id, number, chunk['start_seq'], chunk['end_seq'],
                                           chunk['start_time'], chunk['end_time']))
    return True
