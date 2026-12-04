"""Read transcript JSON artifacts for legacy file-based jobs."""

import json
from pathlib import Path

from radiofrance.libs.radiofrance.transcript_json import validate_segments
from radiofrance.libs.radiofrance.types import TranscriptSegment


def read_segments(path: Path) -> list[TranscriptSegment]:
    """Read and validate segments, preserving their original order."""
    data: object = json.loads(path.read_text(encoding='utf-8'))
    return validate_segments(data)
