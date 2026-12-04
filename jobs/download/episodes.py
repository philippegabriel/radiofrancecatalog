"""Download episode metadata into PostgreSQL for one selected processing run."""

import argparse
from contextlib import closing
import os
from pathlib import Path
from typing import cast

import psycopg2

from download.episode_selection import read_selection
from download.fetch_episodes import fetch_all
from radiofrance.libs.database.insert_episodes import episode_run_context, insert_episode, select_existing_episodes
from radiofrance.libs.radiofrance.episodes import CatalogueRow
from radiofrance.libs.radiofrance.date_range import date_range


def download_episodes(run_id: int, show: str, api_key: str, dsn: str = '',
                      selection_path: Path | None = None) -> int:
    """Fetch a complete metadata page sequence and commit episodes oldest first.

    Each episode and its run membership commit atomically. Fetching and validating
    the complete selection before writes, then saving in timestamp order, ensures
    an interrupted incremental run can resume safely from the watermark.
    Existing episodes in scope are also selected for subsequent processing.
    """
    if not api_key.strip():
        raise ValueError('RADIOFRANCE_API_KEY is missing or empty')
    with closing(psycopg2.connect(dsn, connect_timeout=10)) as connection:
        context = episode_run_context(connection, run_id, show)
        connection.rollback()
        bounds = date_range(context['from_date'], context['to_date'])
        selection = read_selection(selection_path, show) if selection_path else None
        if selection and (bounds['from_date'] or bounds['to_date']):
            raise ValueError('Fixed episode selection cannot be combined with date bounds')
        ranged = bool(bounds['from_date'] or bounds['to_date'])
        cutoff = (min(e['published_ts'] for e in selection['episodes']) - 1 if selection else
                  max(0, (bounds['start_timestamp'] or 0) - 1) if ranged else max(0, context['cutoff'] - 1))
        expected = {episode['episode_id'] for episode in selection['episodes']} if selection else None
        rows: list[CatalogueRow] = []
        seen: set[str] = set()
        for item in fetch_all(api_key.strip(), context['show_url'], since_ts=cutoff, until_ts=bounds['end_timestamp']):
            if expected is not None and item['id'] not in expected:
                continue
            timestamp = item['published_ts']
            if timestamp is None or isinstance(timestamp, bool):
                raise ValueError('Missing or invalid publication timestamp')
            published = int(timestamp)
            if bounds['start_timestamp'] is not None and published < bounds['start_timestamp']:
                continue
            if item['show'] != show or item['id'] in seen:
                raise ValueError('Unexpected show or duplicate episode identity')
            seen.add(item['id'])
            row = cast(CatalogueRow, dict(item))
            row['published_ts'] = published
            rows.append(row)
        if expected is not None and expected != seen:
            raise ValueError(f'Selected catalogue episodes unavailable: {sorted(expected - seen)}')
        rows.sort(key=lambda row: (row['published_ts'], row['id']))
        if selection is None:
            selected = select_existing_episodes(connection, run_id, show)
            print(f'Existing episodes selected for {show}: {selected}', flush=True)
        for row in rows:
            insert_episode(connection, run_id, show, row)
        print(f'Episode metadata processed for {show}: {len(rows)}', flush=True)
        return len(rows)


def main() -> None:
    """Read the API secret and run the metadata job with libpq connection settings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database-run-id', required=True, type=int)
    parser.add_argument('--show', required=True)
    parser.add_argument('--api-key-file', type=Path)
    parser.add_argument('--episode-selection', type=Path)
    args = parser.parse_args()
    key = args.api_key_file.read_text(encoding='utf-8') if args.api_key_file else os.environ.get('RADIOFRANCE_API_KEY', '')
    download_episodes(args.database_run_id, args.show, key, selection_path=args.episode_selection)


if __name__ == '__main__':
    main()
