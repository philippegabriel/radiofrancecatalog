"""Read-only ordered packing experiment: exact 384/512 tokens, no character target."""

import argparse
from collections import Counter
from collections.abc import Callable
import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import time
from typing import TypedDict, cast

from tokenizers import Tokenizer
from psycopg2.extensions import connection as Connection
from audit_token_lengths import ROOT, SQL, ModelIdentity, connect_database


type CountTokens = Callable[[str], int]


class Piece(TypedDict):
    seq: int
    text: str
    start: float
    end: float
    fragment: bool


class Sample(TypedDict):
    episode_id: int
    show: str
    segment_count: int
    length_quartile: int
    source_tokens: int
    cohort: str


class DurationIssue(TypedDict):
    episode_id: int
    chunk_no: int
    first_seq: int
    last_seq: int


class Summary(TypedDict):
    chunks: int
    formatted_tokens: int
    padded_capacity: int
    padding_tokens: int
    padding_percent: float
    mean_input_tokens: float
    input_token_percentiles: dict[str, float]
    duration_seconds: dict[str, float]
    valid_duration_samples: int
    invalid_timestamp_chunks: list[DurationIssue]
    mean_segments_or_fragments: float
    split_original_segments: int
    additional_fragments: int
    chunks_with_estimated_fragment_timing: int
    terminal_chunks: int
    terminal_padding_percent: float
    nonterminal_padding_percent: float


class Comparison(TypedDict):
    snapshot_started_at: str
    completed_at: str
    elapsed_seconds: float
    model: ModelIdentity
    database_model_id: int
    limits: list[int]
    character_limit: None
    minimum_tail_size: None
    source_tokens_definition: str
    padding_definition: str
    oversized_policy: str
    source_tokens: dict[str, int]
    show_counts: dict[str, dict[str, int]]
    selected_episodes: list[Sample]
    results: dict[str, dict[str, Summary]]


@dataclass
class Statistics:
    tokens: list[int] = field(default_factory=list)
    durations: list[float] = field(default_factory=list)
    segment_counts: list[int] = field(default_factory=list)
    split_segments: int = 0
    additional_fragments: int = 0
    fragment_chunks: int = 0
    terminal_tokens: list[int] = field(default_factory=list)
    invalid_durations: list[DurationIssue] = field(default_factory=list)

    def summary(self, limit: int) -> Summary:
        """Compute weighted fixed-shape padding and observed timestamp distributions."""
        n = len(self.tokens)
        actual = sum(self.tokens)
        capacity = n * limit
        terminal_capacity = len(self.terminal_tokens) * limit
        nonterminal_capacity = capacity - terminal_capacity
        terminal_used = sum(self.terminal_tokens)
        return {'chunks': n, 'formatted_tokens': actual, 'padded_capacity': capacity,
            'padding_tokens': capacity - actual,
            'padding_percent': 100 * (capacity - actual) / capacity if capacity else 0,
            'mean_input_tokens': actual / n if n else 0,
            'input_token_percentiles': percentiles(self.tokens),
            'duration_seconds': percentiles(self.durations),
            'valid_duration_samples': len(self.durations),
            'invalid_timestamp_chunks': self.invalid_durations,
            'mean_segments_or_fragments': sum(self.segment_counts) / n if n else 0,
            'split_original_segments': self.split_segments,
            'additional_fragments': self.additional_fragments,
            'chunks_with_estimated_fragment_timing': self.fragment_chunks,
            'terminal_chunks': len(self.terminal_tokens),
            'terminal_padding_percent': 100 * (terminal_capacity - terminal_used) / terminal_capacity if terminal_capacity else 0,
            'nonterminal_padding_percent': 100 * (nonterminal_capacity - (actual - terminal_used)) / nonterminal_capacity if nonterminal_capacity else 0}


def percentiles(values: list[int] | list[float]) -> dict[str, float]:
    """Return exact nearest-rank quantiles and extrema, without NumPy."""
    ordered = sorted(values)
    if not ordered:
        return {}
    result = {f'p{q}': float(ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]) for q in (10, 50, 90, 95, 99)}
    return {'minimum': float(ordered[0]), **result, 'maximum': float(ordered[-1]),
            'mean': sum(ordered) / len(ordered)}


def split_segment(segment: Piece, count: CountTokens, limit: int) -> list[Piece]:
    """Split only an oversized segment at whitespace, with a character fallback.

    Retain its parent sequence ID and all non-whitespace text in strict order.
    Fragment timestamps are proportional character-offset estimates, not new ASR
    alignment. This is experimental policy only; no database content is changed.
    """
    original = segment['text'].strip()
    if count(original) <= limit:
        return [{**segment, 'text': original}]
    pieces: list[Piece] = []
    offset = 0
    while offset < len(original):
        while offset < len(original) and original[offset].isspace():
            offset += 1
        if offset == len(original):
            break
        remaining = original[offset:]
        if count(remaining) <= limit:
            end = len(original)
        else:
            boundaries = [match.start() for match in re.finditer(r'\s+', remaining) if match.start() > 0]
            # If even the first word is too large, preserve its text using a
            # character boundary. Always verify the resulting formatted input.
            if not boundaries or count(remaining[:boundaries[0]]) > limit:
                boundaries = list(range(1, len(remaining) + 1))
            low, high, fit = 0, len(boundaries) - 1, 0
            while low <= high:
                middle = (low + high) // 2
                if count(remaining[:boundaries[middle]].strip()) <= limit:
                    fit = boundaries[middle]
                    low = middle + 1
                else:
                    high = middle - 1
            if fit == 0:
                raise ValueError('Even one character cannot fit the formatted token ceiling')
            end = offset + fit
        text = original[offset:end].strip()
        if not text or count(text) > limit:
            raise ValueError('Invalid experimental fragment')
        duration = segment['end'] - segment['start']
        pieces.append({'seq': segment['seq'], 'text': text,
            'start': segment['start'] + duration * offset / len(original),
            'end': segment['start'] + duration * end / len(original), 'fragment': True})
        offset = end
    if re.sub(r'\s+', ' ', ' '.join(piece['text'] for piece in pieces)) != re.sub(r'\s+', ' ', original):
        raise ValueError('Splitting changed source text')
    return pieces


def pack(segments: list[Piece], count: CountTokens, limit: int) -> tuple[list[list[Piece]], int, int]:
    """Next-fit consecutive pieces using exact combined token counts, resetting per transcript."""
    chunks: list[list[Piece]] = []
    current: list[Piece] = []
    text = ''
    splits = extras = 0
    for segment in segments:
        if not segment['text'].strip():
            continue
        pieces = split_segment(segment, count, limit)
        if len(pieces) > 1:
            splits += 1
            extras += len(pieces) - 1
        for piece in pieces:
            candidate = text + ' ' + piece['text'] if current else piece['text']
            if current and count(candidate) > limit:
                chunks.append(current)
                current = []
                candidate = piece['text']
            current.append(piece)
            text = candidate
    if current:
        chunks.append(current)
    for chunk in chunks:
        if count(' '.join(piece['text'] for piece in chunk)) > limit:
            raise ValueError('Packed chunk exceeds token ceiling')
    return chunks, splits, extras


def read_segments(database: Connection, episode_id: int, expected: int) -> list[Piece]:
    """Read one complete ordered transcript in the current read-only snapshot."""
    with database.cursor() as cursor:
        cursor.execute((SQL / 'select_packing_transcript.sql').read_text(), (episode_id,))
        rows = cursor.fetchall()
    if len(rows) != expected or any(row[0] != index for index, row in enumerate(rows)):
        raise ValueError(f'Episode {episode_id}: incomplete transcript')
    return [{'seq': int(seq), 'text': text.strip(), 'start': float(start), 'end': float(end), 'fragment': False}
            for seq, start, end, text in rows]


def main() -> None:
    """Select a fixed balanced corpus, compare exact packing, and write measurements only.

    All source/database queries are read-only. Save selected episode identities,
    per-chunk numeric metrics and aggregate JSON, without transcript text. Include
    all audited oversized-segment episodes in a separate stress-test cohort.
    No model compilation, inference, deployment or pipeline modifications occur.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target-source-tokens', type=int, default=2_000_000)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    audit = json.loads((ROOT / 'docs/performance/segment-token-audit-2026-12-10.json').read_text())
    identity = cast(ModelIdentity, audit['model'])
    model_id = int(audit['database_model_id'])
    tokenizer = Tokenizer.from_file(audit['tokenizer'])
    tokenizer.no_padding()
    tokenizer.no_truncation()

    def count(text: str) -> int:
        """Count the exact formatted document, including special tokens once."""
        return len(tokenizer.encode(identity['document_prefix'] + text, add_special_tokens=True).ids)

    started = time.monotonic()
    snapshot_started = datetime.now(timezone.utc).isoformat()
    statistics = {cohort: {limit: Statistics() for limit in (384, 512)} for cohort in ('representative', 'oversized_stress')}
    source_totals = {cohort: 0 for cohort in statistics}
    selected: list[Sample] = []
    args.output.parent.mkdir(parents=True, exist_ok=True)
    database = connect_database()
    try:
        database.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with database.cursor() as cursor:
            cursor.execute((SQL / 'select_packing_candidates.sql').read_text(), (model_id,))
            candidates = cursor.fetchall()
            cursor.execute((SQL / 'select_packing_stress_cases.sql').read_text(), (model_id,))
            stress = cursor.fetchall()
        with args.output.with_suffix('.csv').open('w', newline='') as output:
            writer = csv.writer(output)
            writer.writerow(['cohort', 'show', 'episode_id', 'limit', 'chunk_no', 'formatted_tokens',
                             'padding_tokens', 'segments_or_fragments', 'audio_seconds', 'estimated_fragment_timing', 'invalid_timestamp'])
            for cohort, choices in (('representative', candidates), ('oversized_stress', stress)):
                for episode_id, show, expected, quartile_or_max in choices:
                    if cohort == 'representative' and source_totals[cohort] >= args.target_source_tokens:
                        break
                    segments = read_segments(database, episode_id, expected)
                    source = len(tokenizer.encode(' '.join(item['text'] for item in segments if item['text']),
                                                  add_special_tokens=False).ids)
                    source_totals[cohort] += source
                    selected.append({'episode_id': episode_id, 'show': show, 'segment_count': expected,
                        'length_quartile': quartile_or_max if cohort == 'representative' else 0,
                        'source_tokens': source, 'cohort': cohort})
                    for limit in (384, 512):
                        chunks, splits, extras = pack(segments, count, limit)
                        stats = statistics[cohort][limit]
                        stats.split_segments += splits
                        stats.additional_fragments += extras
                        for index, chunk in enumerate(chunks):
                            used = count(' '.join(item['text'] for item in chunk))
                            duration = chunk[-1]['end'] - chunk[0]['start']
                            invalid_time = duration < 0 or any(item['end'] < item['start'] for item in chunk)
                            if invalid_time:
                                stats.invalid_durations.append({'episode_id': episode_id, 'chunk_no': index,
                                    'first_seq': chunk[0]['seq'], 'last_seq': chunk[-1]['seq']})
                            fragmented = any(item['fragment'] for item in chunk)
                            stats.tokens.append(used)
                            if not invalid_time:
                                stats.durations.append(duration)
                            stats.segment_counts.append(len(chunk))
                            stats.fragment_chunks += fragmented
                            if index == len(chunks) - 1:
                                stats.terminal_tokens.append(used)
                            writer.writerow([cohort, show, episode_id, limit, index, used, limit-used,
                                             len(chunk), '' if invalid_time else duration, fragmented, invalid_time])
                    if len(selected) % 10 == 0:
                        print(f'{cohort}: {source_totals[cohort]:,} source tokens; '
                              f'{len(selected)} total episodes; {time.monotonic()-started:.0f}s elapsed', flush=True)
        database.rollback()
    finally:
        database.close()
    result: Comparison = {'snapshot_started_at': snapshot_started, 'completed_at': datetime.now(timezone.utc).isoformat(),
        'elapsed_seconds': time.monotonic()-started, 'model': identity, 'database_model_id': model_id,
        'limits': [384, 512], 'character_limit': None, 'minimum_tail_size': None,
        'source_tokens_definition': 'Whole transcript text, joined by spaces, without document prefix or special tokens.',
        'padding_definition': '100 * sum(limit - exact formatted input tokens) / sum(limit), including transcript tails.',
        'oversized_policy': 'Whitespace split, character fallback; original sequence retained; proportional character-based fragment timing.',
        'source_tokens': source_totals,
        'show_counts': {cohort: dict(Counter(item['show'] for item in selected if item['cohort']==cohort)) for cohort in statistics},
        'selected_episodes': selected,
        'results': {cohort: {str(limit): stats.summary(limit) for limit, stats in limits.items()}
                    for cohort, limits in statistics.items()}}
    args.output.write_text(json.dumps(result, indent=2)+'\n')
    print(f'Complete. Results: {args.output}', flush=True)


if __name__ == '__main__':
    main()
