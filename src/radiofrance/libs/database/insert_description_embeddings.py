"""Select and publish episode description embeddings for a processing run."""

from importlib.resources import files
import json
import math
from typing import TypedDict

from psycopg2.extensions import STATUS_READY, connection as Connection


class DescriptionIdentity(TypedDict):
    model_id: str
    revision: str
    precision: str
    dimensions: int
    normalized: bool
    document_template: str
    query_prefix: str
    max_tokens: int


class PendingDescription(TypedDict):
    episode_id: int
    title: str | None
    description: str


def _sql(name: str) -> str:
    return files('radiofrance.libs.database').joinpath('sql', f'{name}.sql').read_text(encoding='utf-8')


def validate_description_run(connection: Connection, run_id: int, show: str,
                             identity: DescriptionIdentity) -> None:
    """Verify that the show is selected and the run uses the same base model."""
    with connection.cursor() as cursor:
        cursor.execute(_sql('description_run_context'), (run_id, show))
        row = cursor.fetchone()
        if row is None:
            raise ValueError('Run/show is not selected or transcript model is not registered')
        configuration = row[0]
        shared = ('model_id', 'revision', 'precision', 'dimensions', 'normalized', 'query_prefix', 'max_tokens')
        if any(configuration.get(key) != identity[key] for key in shared):
            raise ValueError('Description model is incompatible with the run model')


def register_description_model(connection: Connection, identity: DescriptionIdentity) -> int:
    """Register a description formatting identity without changing the run model."""
    if connection.status != STATUS_READY:
        raise ValueError('register_description_model requires an idle connection')
    with connection, connection.cursor() as cursor:
        cursor.execute(_sql('register_description_model'), (json.dumps(identity),))
        return int(cursor.fetchone()[0])


def find_episodes_needing_descriptions(connection: Connection, run_id: int, show: str,
                                        identity: DescriptionIdentity, *, after_episode_id: int = 0,
                                        limit: int = 100) -> list[PendingDescription]:
    """Read a page of selected descriptions missing a matching current vector."""
    if after_episode_id < 0 or limit < 1:
        raise ValueError('limit must be positive and after_episode_id nonnegative')
    with connection.cursor() as cursor:
        cursor.execute(_sql('find_episodes_needing_descriptions'),
                       (run_id, show, after_episode_id, json.dumps(identity), limit))
        return [{'episode_id': row[0], 'title': row[1], 'description': row[2]} for row in cursor.fetchall()]


def insert_description_embedding(connection: Connection, run_id: int, show: str, item: PendingDescription,
                                 model_id: int, identity: DescriptionIdentity, vector: list[float]) -> None:
    """Commit a vector only if its selected episode still has the encoded text.

    Update an existing compatible model row if its source text changed; otherwise
    use the registered model. The caller's connection must be idle.
    """
    if connection.status != STATUS_READY:
        raise ValueError('insert_description_embedding requires an idle connection')
    if (len(vector) != identity['dimensions'] or any(not math.isfinite(x) for x in vector)
            or abs(math.sqrt(sum(x*x for x in vector)) - 1) >= 0.0001):
        raise ValueError('Invalid normalized embedding vector')
    with connection, connection.cursor() as cursor:
        cursor.execute(_sql('select_description_source'), (run_id, item['episode_id'], show))
        source = cursor.fetchone()
        if source is None or source != (item['title'], item['description']):
            raise ValueError('Episode is not selected or description changed during encoding')
        cursor.execute(_sql('select_description_model'), (item['episode_id'], json.dumps(identity)))
        existing = cursor.fetchone()
        target = int(existing[0]) if existing else model_id
        cursor.execute(_sql('insert_description_embedding'), (target, json.dumps(vector), run_id,
                       run_id, item['episode_id'], show, item['title'], item['description']))
        if cursor.fetchone() is None:
            raise ValueError('Episode is not selected or description changed during encoding')
