"""Read-only full-corpus input-length audit using the pinned standalone tokenizer.

Stream chunk boundaries and transcript segments once, reconstruct the exact
pipeline document strings, and retain only histograms and longest-input IDs.
No vectors, model weights, database writes or corpus exports are produced.
"""

import argparse
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
import itertools
import json
import math
import os
from pathlib import Path
import shlex
import time
from typing import Literal, TypedDict, cast

import psycopg2
from psycopg2.extensions import connection as Connection
from tokenizers import Tokenizer

ROOT = Path(__file__).resolve().parents[2]
SQL = Path(__file__).with_name('token-audit-sql')
BUCKETS = (384, 512, 768, 1024, 2048, 4096, 8192)
type ChunkRow = tuple[int, int, int, int, int, str]
type SegmentRow = tuple[int, int, str]
type DescriptionRow = tuple[int, str | None, str, str]


class Outlier(TypedDict):
    tokens: int
    episode_id: int
    strategy_id: int | None
    chunk_no: int | None
    show: str


class Bucket(TypedDict):
    limit: int
    fitting: int
    percent: float


class Summary(TypedDict):
    count: int
    minimum: int
    maximum: int
    mean: float
    percentiles: dict[str, int]
    buckets: list[Bucket]
    longest: list[Outlier]
    histogram: dict[int, int]


class ModelIdentity(TypedDict):
    model_id: str
    revision: str
    precision: str
    dimensions: int
    normalized: bool
    document_prefix: str
    query_prefix: str
    max_tokens: int


class Strategy(TypedDict):
    id: int
    configuration: dict[str, object]


class AuditResult(TypedDict):
    completed_at: str
    elapsed_seconds: float
    model: ModelIdentity
    tokenizer: str
    special_tokens_included: bool
    truncation: bool
    strategies: list[Strategy]
    groups: dict[str, Summary]


@dataclass(frozen=True)
class Document:
    kind: Literal['transcript', 'description']
    episode_id: int
    strategy_id: int | None
    chunk_no: int | None
    show: str
    text: str


@dataclass
class Statistics:
    histogram: Counter[int] = field(default_factory=Counter)
    longest: list[Outlier] = field(default_factory=list)

    def add(self, document: Document, tokens: int) -> None:
        """Record an exact count without retaining full document text."""
        self.histogram[tokens] += 1
        if len(self.longest) < 10 or tokens > self.longest[-1]['tokens']:
            self.longest.append({'tokens': tokens, 'episode_id': document.episode_id,
                'strategy_id': document.strategy_id, 'chunk_no': document.chunk_no,
                'show': document.show})
            self.longest.sort(key=lambda value: value['tokens'], reverse=True)
            del self.longest[10:]

    def summary(self) -> Summary:
        """Calculate exact nearest-rank percentiles and bucket coverage."""
        count = self.histogram.total()
        ordered = sorted(self.histogram.items())
        percentiles: dict[str, int] = {}
        for quantile in (50, 75, 90, 95, 99, 99.9):
            rank = max(1, math.ceil(count * quantile / 100))
            cumulative = 0
            for tokens, frequency in ordered:
                cumulative += frequency
                if cumulative >= rank:
                    percentiles[str(quantile)] = tokens
                    break
        buckets: list[Bucket] = []
        for limit in BUCKETS:
            fitting = sum(frequency for tokens, frequency in ordered if tokens <= limit)
            buckets.append({'limit': limit, 'fitting': fitting,
                            'percent': 100 * fitting / count if count else 0})
        return {'count': count, 'minimum': ordered[0][0] if ordered else 0,
            'maximum': ordered[-1][0] if ordered else 0,
            'mean': sum(tokens * frequency for tokens, frequency in ordered) / count if count else 0,
            'percentiles': percentiles, 'buckets': buckets, 'longest': self.longest,
            'histogram': dict(ordered)}


def connect_database() -> Connection:
    """Use local libpq settings, falling back to Compose's application credentials."""
    settings: dict[str, str] = {}
    for line in (ROOT / '.env').read_text().splitlines():
        name, separator, value = line.partition('=')
        if separator and name.strip() in ('RF_DATABASE_PASSWORD', 'RF_DATABASE_PORT'):
            parsed = shlex.split(value, comments=True)
            if parsed:
                settings[name.strip()] = parsed[0]
    return psycopg2.connect(host=os.environ.get('PGHOST', '127.0.0.1'),
        port=os.environ.get('PGPORT', settings.get('RF_DATABASE_PORT', '55432')),
        dbname=os.environ.get('PGDATABASE', 'radiofrance'),
        user=os.environ.get('PGUSER', 'radiofrance'),
        password=os.environ.get('PGPASSWORD', settings.get('RF_DATABASE_PASSWORD', 'radiofrance-dev')))


def transcript_documents(database: Connection, prefix: str) -> Iterator[Document]:
    """Merge ordered server cursors; reconstruct every strategy with bounded memory."""
    with database.cursor(name='audit_chunks') as chunks, database.cursor(name='audit_segments') as segments:
        chunks.itersize = segments.itersize = 4096
        chunks.execute((SQL / 'select_chunks.sql').read_text())
        segments.execute((SQL / 'select_segments.sql').read_text())
        grouped = iter(itertools.groupby(cast(Iterator[SegmentRow], segments), key=lambda row: row[0]))
        for episode_id, episode_chunks in itertools.groupby(cast(Iterator[ChunkRow], chunks), key=lambda row: row[0]):
            while True:
                segment_id, rows = next(grouped)
                if segment_id == episode_id:
                    texts = {row[1]: row[2].strip() for row in rows}
                    break
                if segment_id > episode_id:
                    raise ValueError(f'Missing transcript segments for episode {episode_id}')
            for _, strategy_id, chunk_no, start, end, show in episode_chunks:
                values = [texts[seq] for seq in range(start, end + 1)]
                text = ' '.join(value for value in values if value)
                if not text:
                    raise ValueError(f'Empty chunk: {episode_id}/{strategy_id}/{chunk_no}')
                yield Document('transcript', episode_id, strategy_id, chunk_no, show, prefix + text)


def description_documents(database: Connection) -> Iterator[Document]:
    """Format all nonblank episode descriptions exactly as the current stage does."""
    with database.cursor(name='audit_descriptions') as cursor:
        cursor.itersize = 2048
        cursor.execute((SQL / 'select_descriptions.sql').read_text())
        for episode_id, title, description, show in cast(Iterator[DescriptionRow], cursor):
            yield Document('description', episode_id, None, None, show,
                f'title: {(title or "").strip() or "none"} | text: {description.strip()}')


def main() -> None:
    """Audit a consistent read-only snapshot and write compact distribution statistics."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    identity = cast(ModelIdentity, json.loads((ROOT / 'src/radiofrance/config/embedding.json').read_text()))
    tokenizer_path = Path.home() / '.cache/huggingface/hub/models--google--embeddinggemma-2/snapshots' / identity['revision'] / 'tokenizer.json'
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    tokenizer.no_padding()
    tokenizer.no_truncation()
    started = time.monotonic()
    groups: dict[str, Statistics] = {}
    total = 0
    with connect_database() as database:
        database.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with database.cursor() as cursor:
            cursor.execute((SQL / 'select_metadata.sql').read_text())
            strategies: list[Strategy] = [{'id': row[0], 'configuration': row[1]} for row in cursor.fetchall()]
        documents = itertools.chain(transcript_documents(database, identity['document_prefix']),
                                    description_documents(database))
        for batch in itertools.batched(documents, 512):
            encodings = tokenizer.encode_batch([document.text for document in batch], add_special_tokens=True)
            for document, encoding in zip(batch, encodings, strict=True):
                key = f'chunk_strategy_{document.strategy_id}' if document.kind == 'transcript' else 'episode_descriptions'
                if key not in groups:
                    groups[key] = Statistics()
                groups[key].add(document, len(encoding.ids))
            total += len(batch)
            if total % 25600 == 0:
                elapsed = time.monotonic() - started
                print(f'Audited {total:,} inputs in {elapsed:.1f}s ({total / elapsed:.0f}/s)', flush=True)
        database.rollback()
    result: AuditResult = {'completed_at': datetime.now(timezone.utc).isoformat(),
        'elapsed_seconds': time.monotonic() - started, 'model': identity,
        'tokenizer': str(tokenizer_path), 'special_tokens_included': True,
        'truncation': False, 'strategies': strategies,
        'groups': {name: stats.summary() for name, stats in groups.items()}}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(f'Completed: {total:,} inputs; results: {args.output}', flush=True)


if __name__ == '__main__':
    main()
