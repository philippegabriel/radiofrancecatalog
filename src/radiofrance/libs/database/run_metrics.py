"""Read committed progress for a pipeline run."""

from contextlib import closing
from importlib.resources import files
from typing import TypedDict

import psycopg2


class ShowMetrics(TypedDict):
    selection_complete: bool
    episodes_generated: int
    transcripts_checked: int
    transcripts_generated: int
    chunks_generated: int
    chunks_estimate: int
    unchunked_transcripts: int
    model_known: bool
    episodes: int
    transcripts: int
    chunks: int
    embeddings: int
    generated: int
    description_embeddings: int
    descriptions_generated: int
    descriptions_eligible: int


def show_metrics(dsn: str, run_id: int, show: str) -> ShowMetrics:
    """Read provenance counts and estimate unchunked transcripts by character length.

    Empty checked transcripts count as completed work. Airflow supplies selection
    completion separately: an empty membership table can mean download is pending.
    Estimates cover only transcripts already acquired, not future downloads."""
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
                    'descriptions_generated': row[6], 'descriptions_eligible': row[7],
                    'model_known': row[8], 'episodes_generated': row[9],
                    'transcripts_checked': row[10], 'transcripts_generated': row[11],
                    'chunks_generated': row[12], 'chunks_estimate': row[13],
                    'unchunked_transcripts': row[14], 'selection_complete': False}


