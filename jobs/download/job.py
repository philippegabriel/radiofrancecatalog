"""Acquire a show's catalogue delta and transcripts using local-file boundaries."""

import argparse
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import TypedDict, NotRequired
from radiofrance.libs.radiofrance.date_range import DateRange, date_range
from radiofrance.libs.artifacts.storage import ensure_directory, publish, shared_metadata, replace_file
from radiofrance.libs.radiofrance.shows import show_url as validate_show_url
from download.episode_selection import read_selection

from radiofrance.libs.radiofrance.episodes import CatalogueRow
from radiofrance.libs.artifacts.episodes import SHOWS, EpisodeFiles, read_rows
from download.download_state import read_download_state
from download.fetch_transcripts import aod_uuid, fetch_transcript, write_transcript_json
from download.fetch_episodes import fetch_all


class Artifact(TypedDict):
    path: str


class TranscriptArtifact(Artifact):
    episode_id: str


class DownloadManifest(TypedDict):
    date_range: NotRequired[DateRange]
    artifact_root: NotRequired[str]
    version: int
    show: str
    cutoff_timestamp: int
    new_episode_count: int
    database_episode_count: int
    episodes: EpisodeFiles
    transcripts: list[TranscriptArtifact]


def artifact(path: Path, root: Path) -> Artifact:
    """Identify a published file by relative path for later staging."""
    return {'path': str(path.relative_to(root))}


def run_download(show: str, output: Path, api_key: str,
                 transcript_delay: float = 1.0, episode_selection: Path | None = None,
                 dsn: str = '', data_root: Path | None = None, show_url: str | None = None,
                 from_date: str | None = None, to_date: str | None = None) -> DownloadManifest:
    """Read PostgreSQL's watermark, fetch a metadata delta and download its transcripts.

    The database is read only and closed before acquisition. Include the watermark
    second in API retrieval, then skip its already-committed identities so unseen
    episodes sharing that second are retained. An empty show starts from zero.
    Fixed-selection mode requires an empty show and enforces exact fixture IDs and
    transcript counts. Database failures never fall back to a full download.
    Publish raw transcripts and a version-2 completion manifest atomically;
    failure leaves the database watermark and final output unchanged. No database
    writes, catalogue CSVs, S3 publication or Airflow asset events occur here.
    An explicit from_date/to_date selects inclusive Paris calendar days, bypasses
    the latest watermark and skips all committed IDs, allowing older backfills.
    Bounds are applied before transcript requests and recorded in the manifest.
    With data_root, reuse transcripts by episode ID and publish newly acquired
    JSON there. Episode metadata is stored under episodes/<id>.json; only the
    completion manifest is stored in output. Shared
    transcripts can survive failures and be reused before a database commit.
    """
    bounds = date_range(from_date, to_date)
    ranged = bounds['from_date'] is not None or bounds['to_date'] is not None
    if ranged and episode_selection:
        raise ValueError('Date ranges cannot be combined with a fixed episode selection')
    if data_root is not None:
        data_root = data_root.resolve()
        output = output.resolve()
    if show_url is None:
        if show not in SHOWS:
            raise ValueError(f'Unsupported show without a programme URL: {show}')
        show_url = f'https://www.radiofrance.fr/{SHOWS[show]}/podcasts/{show}'
    programme = validate_show_url(show_url)
    if programme['slug'] != show:
        raise ValueError('Show URL does not match the selected show')
    if not api_key.strip():
        raise ValueError('RADIOFRANCE_API_KEY is missing or empty. Export it before running the download job.')
    api_key = api_key.strip()
    if transcript_delay < 0:
        raise ValueError('Transcript delay must be nonnegative')
    if output.exists():
        raise FileExistsError(f'Use a fresh output directory: {output}')
    state = read_download_state(show, dsn, include_all_ids=True) if ranged else read_download_state(show, dsn)
    cutoff = state['cutoff_timestamp']
    selection = read_selection(episode_selection, show) if episode_selection else None
    if selection and state['episode_count']:
        raise ValueError('Fixed episode selection requires an empty show in the database')
    query_cutoff = min(e['published_ts'] for e in selection['episodes']) - 1 if selection else max(0, cutoff - 1)
    if ranged:
        query_cutoff = bounds['start_timestamp'] - 1 if bounds['start_timestamp'] is not None else 0
        print(f"Date range (Europe/Paris): {bounds['from_date'] or 'unbounded'} to {bounds['to_date'] or 'unbounded'}", flush=True)
    print(f"Database cutoff for {show}: {cutoff}; {state['episode_count']} committed episodes", flush=True)
    ensure_directory(output.parent)
    with tempfile.TemporaryDirectory(prefix='.download-job-', dir=output.parent) as staging:
        directory = Path(staging)
        rows = (fetch_all(api_key, programme['url'], since_ts=query_cutoff, until_ts=bounds['end_timestamp'])
                if ranged else fetch_all(api_key, programme['url'], since_ts=query_cutoff))
        expected = {e['episode_id']: e for e in selection['episodes']} if selection else {}
        if selection:
            selected = []
            found: set[str] = set()
            for row in rows:
                if row['id'] in expected and row['id'] not in found:
                    selected.append(row)
                    found.add(row['id'])
                if found == set(expected):
                    break
            if found != set(expected):
                raise ValueError(f'Selected catalogue episodes unavailable: {sorted(set(expected) - found)}')
            rows = selected
        existing = set(state['existing_ids'])
        metadata: list[CatalogueRow] = []
        for row in rows:
            timestamp = row['published_ts']
            if timestamp is None or isinstance(timestamp, bool):
                raise ValueError('Missing or invalid publication timestamp')
            published = int(timestamp)
            if ranged:
                if ((bounds['start_timestamp'] is not None and published < bounds['start_timestamp']) or
                        (bounds['end_timestamp'] is not None and published >= bounds['end_timestamp']) or
                        row['id'] in existing):
                    continue
            if not ranged and published < cutoff:
                raise ValueError('Download returned an episode before the database cutoff')
            if not ranged and not selection and published == cutoff and row['id'] in existing:
                continue
            metadata.append({'show': row['show'], 'id': row['id'], 'published_ts': published,
                'published_iso': row['published_iso'], 'title': row['title'],
                'description': row['description'], 'web_url': row['web_url'],
                'podcast_title': row['podcast_title'], 'podcast_url': row['podcast_url'],
                'player_url': row['player_url']})
        metadata.sort(key=lambda row: (row['published_ts'], row['id']))
        episodes = directory / 'episodes.json'
        episodes.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        # Validate metadata before making transcript requests.
        new_rows = read_rows(episodes, show)
        transcript_dir = directory / 'transcripts'
        transcript_dir.mkdir()
        transcripts: list[TranscriptArtifact] = []
        for index, row in enumerate(new_rows):
            episode_id = row['id']
            if not re.fullmatch(r'[A-Za-z0-9_-]+', episode_id):
                raise ValueError('Episode ID is not a safe filename')
            if index and transcript_delay:
                time.sleep(transcript_delay)
            cached = data_root / 'transcripts' / f'{episode_id}.json' if data_root else None
            transcript = json.loads(cached.read_text()) if cached and cached.is_file() else fetch_transcript(aod_uuid(episode_id))
            if transcript is None:
                raise RuntimeError(f'Transcript unavailable for {episode_id}')
            path = transcript_dir / f'{episode_id}.json'
            with path.open('w', encoding='utf-8') as stream:
                write_transcript_json(transcript, stream)
                stream.write('\n')
            if selection:
                target = expected[episode_id]
                if len(transcript['transcript']) != target['segment_count']:
                    raise ValueError(f'Selected transcript changed: {episode_id}')
            if data_root is not None and cached is not None:
                if not cached.is_file():
                    publish(path, cached)
            transcripts.append({**artifact(path, directory), 'episode_id': episode_id})
        manifest: DownloadManifest = {
            'version': 2, 'show': show, 'cutoff_timestamp': cutoff,
            'new_episode_count': len(new_rows), 'database_episode_count': state['episode_count'],
            'episodes': {'path': 'episodes.json'},
            'transcripts': transcripts,
        }
        if ranged:
            manifest['date_range'] = bounds
        if data_root is not None:
            for item in transcripts:
                local = directory / item['path']
                target = data_root / 'transcripts' / local.name
                if not target.is_file():
                    publish(local, target)
                item['path'] = str(target.relative_to(data_root))
            paths: list[str] = []
            for row in new_rows:
                local = directory / f"{row['id']}.json"
                local.write_text(json.dumps([row], ensure_ascii=False, indent=2) + '\n')
                target = data_root / 'episodes' / local.name
                replace_file(local, target)
                paths.append(str(target.relative_to(data_root)))
            manifest['episodes'] = {'paths': paths}
            episodes.unlink()
            manifest['artifact_root'] = str(shared_metadata(manifest, output, data_root)['artifact_root'])
            import shutil
            shutil.rmtree(transcript_dir)
        (directory / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        # TemporaryDirectory starts at 0700. Publish public podcast artifacts with
        if ranged:
            manifest['date_range'] = bounds
        # read/traverse permissions for Airflow's separate container user, even
        # under a restrictive umask. The API key is never copied into this tree.
        for path in directory.rglob('*'):
            path.chmod(0o755 if path.is_dir() else 0o644)
        directory.chmod(0o755)
        directory.rename(output)
    return manifest


def main() -> None:
    """Download a show using PostgreSQL connection variables and a runtime API secret."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--show', required=True)
    parser.add_argument('--data-root', type=Path, help='Accumulate transcripts under this shared data directory')
    parser.add_argument('--show-url', help='Canonical registered programme URL')
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--from-date', help='Inclusive broadcast date in Europe/Paris: YYYY-MM-DD')
    parser.add_argument('--to-date', help='Inclusive broadcast date in Europe/Paris: YYYY-MM-DD')
    parser.add_argument('--transcript-delay', type=float, default=1.0)
    parser.add_argument('--api-key-file', type=Path, help='Read a runtime-mounted key file instead of the environment')
    parser.add_argument('--episode-selection', type=Path, help='Fixed episode IDs and segment counts; requires an empty show in PostgreSQL')
    args = parser.parse_args()
    api_key = args.api_key_file.read_text(encoding='utf-8') if args.api_key_file else os.environ.get('RADIOFRANCE_API_KEY', '')
    manifest = run_download(args.show, args.output_dir,
                            api_key, args.transcript_delay, args.episode_selection, data_root=args.data_root, show_url=args.show_url,
                            from_date=args.from_date, to_date=args.to_date)
    print(json.dumps(manifest, indent=2))


if __name__ == '__main__':
    main()
