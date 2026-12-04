"""Resolve and register show selections in PostgreSQL."""

from contextlib import closing
from importlib.resources import files
import re

import psycopg2
from psycopg2.extensions import connection as Connection

from radiofrance.libs.radiofrance.shows import Show, ShowSelection, show_url


def resolve_shows(selection: ShowSelection, dsn: str = '') -> list[Show]:
    """Register valid URLs and freeze a deduplicated selection in one DB transaction.

    Inputs come from the trigger form; outputs contain public slugs and URLs only.
    Unknown selected slugs or conflicting URLs roll back all registrations. All
    enabled includes newly registered shows; explicitly selected disabled
    shows can still be processed. This resolver runs at task execution time.
    """
    with closing(psycopg2.connect(dsn, connect_timeout=10)) as connection, connection:
        return resolve_shows_in_transaction(selection, connection)


def resolve_shows_in_transaction(selection: ShowSelection, connection: Connection) -> list[Show]:
    """Resolve and register shows in the caller's transaction, without committing."""
    new = [show_url(url) for url in selection['new_show_url']]
    if not selection['shows'] and not selection['all_enabled'] and not new:
        raise ValueError('Select shows, enable all_enabled, or enter new_show_url')
    if any(not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug) for slug in selection['shows']):
        raise ValueError('Show selections must be show slugs')
    sql = files('radiofrance.libs.database').joinpath('sql')
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL statement_timeout = '30s'")
        for item in new:
            cursor.execute(sql.joinpath('register_show.sql').read_text(), (item['slug'], item['url']))
            registered = cursor.fetchone()
            if registered is None or registered[1] != item['url']:
                raise ValueError(f'Show slug already has another URL: {item["slug"]}')
        cursor.execute(sql.joinpath('select_shows.sql').read_text())
        shows: list[Show] = [{'slug': row[0], 'url': row[1], 'enabled': row[2]} for row in cursor.fetchall()]
        known = {item['slug']: item for item in shows}
        selected = set(selection['shows']) | {item['slug'] for item in new}
        unknown = selected - known.keys()
        if unknown:
            raise ValueError(f'Unknown show slugs: {sorted(unknown)}; provide their URLs to register them')
        if selection['all_enabled']:
            selected.update(item['slug'] for item in shows if item['enabled'])
        if not selected:
            raise ValueError('No enabled shows are registered')
        return [known[slug] for slug in sorted(selected)]


def registry_dsn() -> str:
    """Build the application DSN from Compose settings, or use native libpq defaults."""
    import os
    from psycopg2.extensions import make_dsn
    if not os.environ.get('RF_DATABASE_PASSWORD'):
        return ''
    return make_dsn(host=os.environ.get('RF_DATABASE_HOST', 'postgres'),
        port=os.environ.get('RF_DATABASE_PORT', '5432'), dbname='radiofrance',
        user='radiofrance', password=os.environ['RF_DATABASE_PASSWORD']) or ''


def read_show_choices(dsn: str | None = None) -> list[str]:
    """Read registry slugs for trigger-form suggestions with bounded read-only access.

    Called while parsing DAGs. Database outages or a missing registry log a generic
    warning and return no suggestions, so the DAG remains usable with explicit
    inputs or all_enabled. Runtime selection still validates the current registry.
    No URLs or credentials are written and no database records are modified.
    """
    import logging
    try:
        with closing(psycopg2.connect(registry_dsn() if dsn is None else dsn, connect_timeout=2,
                options='-c statement_timeout=1000')) as connection:
            connection.set_session(readonly=True)
            with connection, connection.cursor() as cursor:
                cursor.execute(files('radiofrance.libs.database').joinpath('sql').joinpath('select_shows.sql').read_text())
                return [row[0] for row in cursor.fetchall()]
    except psycopg2.Error:
        logging.getLogger(__name__).warning('Show dropdown unavailable: registry read failed; runtime selection remains available')
        return []
