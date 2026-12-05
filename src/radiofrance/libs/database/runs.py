"""Freeze an Airflow run and its selected shows in one transaction."""

from contextlib import closing
from datetime import date
from importlib.resources import files
import json
import logging
from typing import TypedDict

import psycopg2

from radiofrance.libs.radiofrance.embedding_config import load_embedding_config
from radiofrance.libs.radiofrance.shows import Show, ShowSelection
from radiofrance.libs.database.shows import resolve_shows_in_transaction


class ProcessingRun(TypedDict):
    id: int
    shows: list[Show]


def _sql(name: str) -> str:
    return files('radiofrance.libs.database').joinpath('sql', f'{name}.sql').read_text(encoding='utf-8')


def create_or_get_run(dsn: str, airflow_run_id: str, selection: ShowSelection,
                      start_date: str | None, end_date: str | None) -> ProcessingRun:
    """Create a run and freeze its shows, or recover that selection after a retry.

    Registering shows, strategy, configured model, run and selection share one transaction.
    A transaction-scoped lock serializes concurrent attempts for the same run.
    Reuse requires matching date bounds; show selection is frozen on first success.
    Model settings are loaded only for a new run and frozen in embedding_model.
    A retry keeps its recorded model even if the configuration file has changed.
    No episode selection is created by this operation.
    """
    if not airflow_run_id:
        raise ValueError('Airflow run ID is required')
    start = date.fromisoformat(start_date) if start_date else None
    end = date.fromisoformat(end_date) if end_date else None
    if start and end and start > end:
        raise ValueError('start date must not be after end date')
    from chunking.chunk_json_to_csv import MIN_SIZE, TARGET_SIZE
    strategy = json.dumps({'name': 'segment-characters', 'version': 1,
                           'target_size': TARGET_SIZE, 'min_size': MIN_SIZE})
    with closing(psycopg2.connect(dsn, connect_timeout=10)) as connection, connection:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (airflow_run_id,))
            cursor.execute(_sql('find_processing_run'), (airflow_run_id,))
            row = cursor.fetchone()
            if row is not None:
                if (row[1], row[2]) != (start, end):
                    raise ValueError('Existing run has different date bounds')
                cursor.execute(_sql('processing_run_shows'), (row[0],))
                shows: list[Show] = [{'slug': item[0], 'url': item[1], 'enabled': item[2]}
                                          for item in cursor.fetchall()]
                if not shows:
                    raise ValueError('Existing run has no selected shows')
                return {'id': row[0], 'shows': shows}
            shows = resolve_shows_in_transaction(selection, connection)
            cursor.execute(_sql('register_chunk_strategy'), (strategy,))
            strategy_id = cursor.fetchone()[0]
            identity = load_embedding_config()
            cursor.execute(_sql('register_embedding_model'), (json.dumps(identity),))
            model_id: int = cursor.fetchone()[0]
            cursor.execute(_sql('insert_processing_run'), (airflow_run_id, start, end, strategy_id, model_id))
            run_id: int = cursor.fetchone()[0]
            logging.getLogger(__name__).info('Processing run %s embedding model:\n%s', run_id,
                '\n'.join(f'  {key}: {json.dumps(value)}' for key, value in identity.items()))
            for show in shows:
                cursor.execute(_sql('insert_run_show'), (run_id, show['slug']))
                if cursor.rowcount != 1:
                    raise ValueError(f'Selected show disappeared: {show["slug"]}')
            return {'id': run_id, 'shows': shows}
