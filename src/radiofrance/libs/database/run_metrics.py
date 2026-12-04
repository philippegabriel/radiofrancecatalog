"""Read committed progress for a pipeline run."""

from contextlib import closing
from importlib.resources import files
from typing import TypedDict

import psycopg2


class ShowMetrics(TypedDict):
    episodes: int
    transcripts: int
    chunks: int
    embeddings: int
    generated: int
    description_embeddings: int
    descriptions_generated: int
    descriptions_eligible: int


def show_metrics(dsn: str, run_id: int, show: str) -> ShowMetrics:
    """Read committed selected and completed counts from a read-only DB snapshot."""
    sql = files('radiofrance.libs.database').joinpath('sql', 'select_run_metrics.sql').read_text(encoding='utf-8')
    with closing(psycopg2.connect(dsn, connect_timeout=10)) as connection:
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            cursor.execute(sql, (run_id, show))
            row = cursor.fetchone()
            if row is None:
                raise ValueError('Could not read run metrics')
            return {'episodes': row[0], 'transcripts': row[1], 'chunks': row[2],
                    'embeddings': row[3], 'generated': row[4], 'description_embeddings': row[5],
                    'descriptions_generated': row[6], 'descriptions_eligible': row[7]}


