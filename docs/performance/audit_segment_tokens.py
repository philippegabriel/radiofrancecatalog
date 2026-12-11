"""Count every database segment with the pinned tokenizer in a read-only snapshot."""

import argparse
import csv
from collections import Counter
from datetime import datetime, timezone
import heapq
import itertools
import json
from pathlib import Path
import time
from typing import TypedDict, cast
from collections.abc import Iterator

from tokenizers import Tokenizer
from audit_token_lengths import ROOT, SQL, ModelIdentity, connect_database


type Segment = tuple[int, int, str | None]


class Outlier(TypedDict):
    episode_id: int
    segment: int
    characters: int
    formatted_tokens: int


class SegmentAudit(TypedDict):
    snapshot_started_at: str
    completed_at: str
    elapsed_seconds: float
    model: ModelIdentity
    database_model_id: int
    segment_counts_file: str
    tokenizer: str
    special_tokens_included: bool
    truncation: bool
    rows_scanned: int
    nonempty_segments: int
    empty_segments: int
    maximum_formatted_tokens: int
    longest: list[Outlier]
    exceeding_limits: dict[str, int]
    over_384_with_fewer_than_384_characters: int
    histogram: dict[int, int]


def main() -> None:
    """Stream all segments, count exact formatted tokens, and save statistics only.

    No sorting/filtering by character length is used. Memory is bounded by one
    batch, the histogram and the twenty longest identifiers. Write per-segment
    identifiers and counts to a temporary CSV for verified bulk import; no corpus text or
    model weights are exported. PostgreSQL uses a read-only repeatable snapshot.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--counts-output', type=Path, required=True)
    args = parser.parse_args()
    identity = cast(ModelIdentity, json.loads((ROOT / 'src/radiofrance/config/embedding.json').read_text()))
    tokenizer_path = (Path.home() / '.cache/huggingface/hub/models--google--embeddinggemma-2'
                      / 'snapshots' / identity['revision'] / 'tokenizer.json')
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    tokenizer.no_padding()
    tokenizer.no_truncation()
    started = time.monotonic()
    snapshot_started = datetime.now(timezone.utc).isoformat()
    histogram: Counter[int] = Counter()
    longest: list[tuple[int, int, int, int]] = []
    rows = empty = short_outliers = 0
    next_report = started + 15
    database = connect_database()
    args.counts_output.parent.mkdir(parents=True, exist_ok=True)
    try:
        database.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with database.cursor() as lookup:
            lookup.execute((SQL / 'select_audit_model.sql').read_text(), (json.dumps(identity),))
            model = lookup.fetchone()
            if model is None:
                raise ValueError('Pinned model identity must already be registered before the audit')
            model_id = int(model[0])
        with args.counts_output.open('x', newline='') as counts_file, database.cursor(name='audit_all_segment_tokens') as cursor:
            writer = csv.writer(counts_file)
            cursor.itersize = 4096
            cursor.execute((SQL / 'select_all_segments.sql').read_text())
            for batch in itertools.batched(cast(Iterator[Segment], cursor), 2048):
                rows += len(batch)
                segments = [(episode, seq, (text or '').strip()) for episode, seq, text in batch]
                nonempty = [(episode, seq, text) for episode, seq, text in segments if text]
                empty += len(batch) - len(nonempty)
                encodings = tokenizer.encode_batch([identity['document_prefix'] + text
                                                    for _, _, text in segments], add_special_tokens=True)
                for (episode, seq, text), encoding in zip(segments, encodings, strict=True):
                    count = len(encoding.ids)
                    writer.writerow((episode, seq, model_id, count))
                    if not text:
                        continue
                    histogram[count] += 1
                    if count > 384 and len(text) < 384:
                        short_outliers += 1
                    item = (count, episode, seq, len(text))
                    if len(longest) < 20:
                        heapq.heappush(longest, item)
                    elif item > longest[0]:
                        heapq.heapreplace(longest, item)
                now = time.monotonic()
                if now >= next_report:
                    print(f'Scanned {rows:,} segments; maximum {max(histogram, default=0):,} formatted tokens; '
                          f'{now - started:.0f}s elapsed', flush=True)
                    next_report = now + 15
        database.rollback()
    finally:
        database.close()
    result: SegmentAudit = {
        'snapshot_started_at': snapshot_started,
        'completed_at': datetime.now(timezone.utc).isoformat(),
        'elapsed_seconds': time.monotonic() - started,
        'model': identity, 'database_model_id': model_id,
        'segment_counts_file': str(args.counts_output.resolve()), 'tokenizer': str(tokenizer_path),
        'special_tokens_included': True, 'truncation': False,
        'rows_scanned': rows, 'nonempty_segments': sum(histogram.values()), 'empty_segments': empty,
        'maximum_formatted_tokens': max(histogram, default=0),
        'longest': [{'episode_id': episode, 'segment': seq, 'characters': characters,
                     'formatted_tokens': count} for count, episode, seq, characters in sorted(longest, reverse=True)],
        'exceeding_limits': {str(limit): sum(frequency for count, frequency in histogram.items() if count > limit)
                             for limit in (384, 512, 768, 1024)},
        'over_384_with_fewer_than_384_characters': short_outliers,
        'histogram': dict(sorted(histogram.items())),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(f'Complete: {rows:,} segments; maximum {result["maximum_formatted_tokens"]} tokens; '
          f'results: {args.output}', flush=True)


if __name__ == '__main__':
    main()
