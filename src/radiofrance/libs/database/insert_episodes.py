"""Run-scoped episode acquisition and idempotent metadata publication."""

from datetime import date
from importlib.resources import files
from typing import TypedDict
from uuid import UUID

from psycopg2.extensions import STATUS_READY, connection as Connection

from radiofrance.libs.radiofrance.episodes import CatalogueRow
from radiofrance.libs.radiofrance.date_range import date_range


class EpisodeRunContext(TypedDict):
    show_id: int
    show_url: str
    from_date: str | None
    to_date: str | None
    cutoff: int


def _sql(name: str) -> str:
    return files('radiofrance.libs.database').joinpath('sql', f'{name}.sql').read_text(encoding='utf-8')


def episode_run_context(connection: Connection, run_id: int, show: str) -> EpisodeRunContext:
    """Read and validate the frozen run/show selection and its current watermark."""
    with connection.cursor() as cursor:
        cursor.execute(_sql('episode_run_context'), (run_id, show))
        row = cursor.fetchone()
        if row is None:
            raise ValueError('Show is not selected in the database run')
        start: date | None = row[2]
        end: date | None = row[3]
        return {'show_id': row[0], 'show_url': row[1],
                'from_date': start.isoformat() if start else None,
                'to_date': end.isoformat() if end else None, 'cutoff': int(row[6])}


def select_existing_episodes(connection: Connection, run_id: int, show: str) -> int:
    """Include existing in-scope episodes, conservatively if model is unspecified.

    Own an idle connection's transaction. Date-bounded runs select all existing
    episodes in the bounds; incremental runs select incomplete work. Until the
    model is identified, all existing episodes are included to avoid missing work.
    """
    if connection.status != STATUS_READY:
        raise ValueError('select_existing_episodes requires an idle connection')
    with connection:
        context = episode_run_context(connection, run_id, show)
        bounds = date_range(context['from_date'], context['to_date'])
        start, end = bounds['start_timestamp'], bounds['end_timestamp']
        with connection.cursor() as cursor:
            cursor.execute(_sql('select_existing_run_episodes'), (run_id, show, start, start, end, end))
            return cursor.rowcount


def insert_episode(connection: Connection, run_id: int, show: str, row: CatalogueRow) -> int:
    """Commit an episode and its run membership together; never overwrite provenance."""
    if connection.status != STATUS_READY:
        raise ValueError('insert_episode requires an idle connection')
    if row['show'] != show or type(row['published_ts']) is not int or row['published_ts'] < 0:
        raise ValueError('Invalid show or publication timestamp')
    try:
        raw_uuid, suffix = row['id'].rsplit('_', 1)
        parsed = UUID(raw_uuid)
        if str(parsed) != raw_uuid or not suffix.isascii() or not suffix.isdigit() or str(int(suffix)) != suffix:
            raise ValueError('Invalid episode identity')
    except (ValueError, AttributeError) as exc:
        raise ValueError('Invalid episode identity') from exc
    with connection:
        context = episode_run_context(connection, run_id, show)
        bounds = date_range(context['from_date'], context['to_date'])
        published = row['published_ts']
        if ((bounds['start_timestamp'] is not None and published < bounds['start_timestamp']) or
                (bounds['end_timestamp'] is not None and published >= bounds['end_timestamp'])):
            raise ValueError('Episode is outside the run date bounds')
        with connection.cursor() as cursor:
            cursor.execute(_sql('insert_episode_identity'), (str(parsed), int(suffix)))
            identity: int = cursor.fetchone()[0]
            cursor.execute(_sql('insert_episode'), (identity, context['show_id'], row['published_iso'], published,
                row['title'], row['description'], row['web_url'], row['podcast_title'], row['podcast_url'],
                row['player_url'], run_id))
            if cursor.fetchone() is None:
                raise ValueError('Episode identity belongs to a different show')
            cursor.execute(_sql('insert_run_episode'), (run_id, identity))
            return identity
