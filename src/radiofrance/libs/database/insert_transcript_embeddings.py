"""Embedding compatibility registration and episode-atomic vector publication."""

from importlib.resources import files
from typing import TypedDict
import json
import math
from radiofrance.libs.radiofrance.embedding_config import (
    EmbeddingIdentity as EmbeddingIdentity, validate_embedding_config)

from psycopg2.extensions import STATUS_READY, connection as Connection


def _sql(name: str) -> str:
    """Read a named, parameterized database operation."""
    return files('radiofrance.libs.database').joinpath('sql', f'{name}.sql').read_text(encoding='utf-8')


class PendingChunkSet(TypedDict):
    """An episode and the original strategy whose chunks need vectors."""

    episode_id: int
    strategy_id: int
    configuration: dict[str, object]


def read_run_model(connection: Connection, run_id: int, show: str) -> tuple[int, int, EmbeddingIdentity]:
    """Read the frozen run model and strategy after verifying the selected show."""
    with connection.cursor() as cursor:
        cursor.execute(_sql('select_run_embedding_model'), (run_id, show))
        row = cursor.fetchone()
        if row is None or row[1] is None:
            raise ValueError('Run/show is not selected or its model/strategy is not registered')
        return int(row[0]), int(row[1]), validate_embedding_config(row[2])


def register_run_model(connection: Connection, run_id: int, identity: EmbeddingIdentity) -> tuple[int, int]:
    """Register compatible vector identity and attach it to the run atomically."""
    if connection.status != STATUS_READY:
        raise ValueError('register_run_model requires an idle connection')
    with connection, connection.cursor() as cursor:
        cursor.execute(_sql('register_embedding_model'), (json.dumps(identity),))
        model_id: int = cursor.fetchone()[0]
        cursor.execute(_sql('set_run_transcript_embedding_model'), (model_id, run_id, model_id))
        row = cursor.fetchone()
        if row is None or row[0] is None:
            raise ValueError('Run not found, has another model, or lacks a chunking strategy')
        return model_id, int(row[0])


def find_episodes_needing_embeddings(connection: Connection, run_id: int, show: str,
                                      *, after_episode_id: int = 0,
                                      limit: int = 100) -> list[PendingChunkSet]:
    """Return missing vectors for each episode’s existing chunk set.

    Each episode has exactly one chunk set. Return its actual strategy and
    configuration so generation never relabels chunk references.
    """
    if after_episode_id < 0 or limit < 1:
        raise ValueError('limit must be positive and after_episode_id nonnegative')
    with connection.cursor() as cursor:
        cursor.execute(_sql('find_episodes_needing_transcript_embeddings'),
                       (run_id, show, after_episode_id, limit))
        return [{'episode_id': int(row[0]), 'strategy_id': int(row[1]),
                 'configuration': dict(row[2])} for row in cursor.fetchall()]


def select_embedding_texts(connection: Connection, run_id: int, show: str, episode_id: int,
                           strategy: int) -> list[str]:
    """Reconstruct ordered chunk texts from complete original transcript segments."""
    with connection.cursor() as cursor:
        cursor.execute(_sql('select_transcript_embedding_chunks'), (strategy, run_id, episode_id, show))
        rows = cursor.fetchall()
    if not rows:
        raise ValueError('Chunk set is not selected in this run and show')
    count = int(rows[0][0])
    if count == 0:
        if len(rows) != 1 or rows[0][1] is not None:
            raise ValueError('Chunk count is inconsistent')
        return []
    result: list[str] = []
    index = 0
    for chunk_no in range(count):
        items = []
        start = index
        while index < len(rows) and rows[index][1] == chunk_no:
            items.append(rows[index])
            index += 1
        if not items or items[0][4] != items[0][2] or items[-1][4] != items[0][3]:
            raise ValueError('Chunk set has missing chunks or segments')
        if any(item[4] != items[0][2] + n for n, item in enumerate(items)):
            raise ValueError('Chunk transcript segment numbering is inconsistent')
        text = ' '.join(item[5].strip() for item in items if item[5].strip())
        if not text or index == start:
            raise ValueError('Chunk text is empty')
        result.append(text)
    if index != len(rows):
        raise ValueError('Chunk count is inconsistent')
    return result


def select_embedding_chunk_bounds(connection: Connection, episode_id: int,
                                  strategy: int) -> list[tuple[int, int, int]]:
    """Read ordered original segment bounds when validating an oversized chunk."""
    with connection.cursor() as cursor:
        cursor.execute(_sql('select_embedding_chunk_bounds'), (episode_id, strategy))
        return [(int(row[0]), int(row[1]), int(row[2])) for row in cursor.fetchall()]


def insert_embedding_set(connection: Connection, run_id: int, show: str, episode_id: int, strategy: int,
                         model_id: int, identity: EmbeddingIdentity, vectors: list[list[float]]) -> bool:
    """Atomically write all normalized vectors; reject an existing compatible set."""
    if connection.status != STATUS_READY:
        raise ValueError('insert_embedding_set requires an idle connection')
    for vector in vectors:
        if (len(vector) != identity['dimensions'] or any(not math.isfinite(x) for x in vector)
                or abs(math.sqrt(sum(x*x for x in vector)) - 1) >= 0.0001):
            raise ValueError('Invalid normalized embedding vector')
    with connection, connection.cursor() as cursor:
        cursor.execute(_sql('insert_transcript_embedding_set'), (model_id, run_id, model_id, run_id, episode_id, strategy, show, json.dumps(identity)))
        row = cursor.fetchone()
        if row is None:
            raise ValueError('Episode is not selected or already has a compatible embedding set')
        if row[0] != len(vectors):
            raise ValueError('Embedding count does not match chunk count')
        statement = _sql('insert_transcript_chunk_embedding')
        for number, vector in enumerate(vectors):
            cursor.execute(statement, (episode_id, strategy, model_id, number, json.dumps(vector)))
    return True
