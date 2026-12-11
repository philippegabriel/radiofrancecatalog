#!/usr/bin/env python3

from collections.abc import Callable
import csv
import sys
from pathlib import Path
from typing import TextIO, Literal
from radiofrance.libs.radiofrance.types import Chunk, TranscriptSegment
from radiofrance.libs.artifacts.transcripts import read_segments
from chunking.strategy import MAX_TOKENS, MIN_SIZE, TARGET_SIZE


def chunk_text(chunk: Chunk) -> str:
    return " ".join(
        segment["text"].strip()
        for _, segment in chunk
    )


def make_chunks(segments: list[TranscriptSegment], *, count_tokens: Callable[[str], int] | None = None,
                max_tokens: int = MAX_TOKENS, episode_id: int | str = 'unknown',
                oversized_policy: Literal['fail', 'singleton'] = 'fail') -> list[Chunk]:
    """Group whole segments, applying an exact token ceiling before appending each one.

    Database stages must supply a formatted-document token counter. The retained
    legacy CSV command omits it and continues to identify its output as the old
    segment-characters strategy. Segment indices and timestamps are unchanged.
    Token-based grouping has no character target or small-tail merge. Oversized
    segments either fail or become isolated, original singleton chunks; the
    database job then stores a bounded derived input without changing the source.
    """
    if max_tokens < 1:
        raise ValueError('Chunk token ceiling must be positive')
    chunks: list[Chunk] = []
    chunk: Chunk = []
    chunk_size = 0

    for seq, segment in enumerate(segments):
        text = segment["text"].strip()

        if not text:
            continue

        if count_tokens is not None:
            segment_tokens = count_tokens(text)
            if segment_tokens > max_tokens and oversized_policy == 'singleton':
                if chunk:
                    chunks.append(chunk)
                    chunk = []
                chunks.append([(seq, segment)])
                continue
            if segment_tokens > max_tokens:
                raise ValueError(f'Episode {episode_id}, segment {seq}: {segment_tokens} tokens '
                                 f'exceeds chunk limit {max_tokens} (prefix and special tokens included)')
            if chunk and count_tokens(chunk_text(chunk) + ' ' + text) > max_tokens:
                chunks.append(chunk)
                chunk = []
                chunk_size = 0

        chunk.append((seq, segment))
        chunk_size += len(text) + 1

        if count_tokens is None and chunk_size >= TARGET_SIZE:
            chunks.append(chunk)
            chunk = []
            chunk_size = 0

    # Keep the final incomplete chunk for now.
    if chunk:
        chunks.append(chunk)

    # Avoid producing a very small final chunk.
    # Merge it into the preceding chunk instead.
    if count_tokens is None and len(chunks) >= 2:
        final_text = chunk_text(chunks[-1])

        combined = chunk_text(chunks[-2]) + ' ' + final_text
        if len(final_text) < MIN_SIZE and (count_tokens is None or count_tokens(combined) <= max_tokens):
            chunks[-2].extend(chunks[-1])
            chunks.pop()

    return chunks


def transcript_to_csv(path: Path, output: TextIO) -> int:
    """Read one transcript, write its seven-column chunk CSV, and return the chunk count.

    Keep original segment numbering and timestamps. The caller owns the output
    stream, allowing the CLI to use stdout and pipeline jobs to stage a file.
    """
    episode_id = path.stem

    chunks = make_chunks(read_segments(path))

    writer = csv.writer(output)

    for chunk_no, chunk in enumerate(chunks):
        start_seq = chunk[0][0]
        end_seq = chunk[-1][0]

        start_time = chunk[0][1]["start"]
        end_time = chunk[-1][1]["end"]

        text = chunk_text(chunk)

        writer.writerow([
            episode_id,
            chunk_no,
            start_seq,
            end_seq,
            start_time,
            end_time,
            text,
        ])
    return len(chunks)


def main() -> None:
    """Convert the supplied transcript to chunk CSV on standard output."""
    if len(sys.argv) != 2:
        print(
            f"Usage: {Path(sys.argv[0]).name} TRANSCRIPT.json",
            file=sys.stderr,
        )
        sys.exit(1)
    transcript_to_csv(Path(sys.argv[1]), sys.stdout)


if __name__ == "__main__":
    main()
