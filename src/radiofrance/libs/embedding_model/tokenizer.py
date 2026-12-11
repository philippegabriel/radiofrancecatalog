"""Count exact formatted inputs with a cached tokenizer, without model weights."""

from collections.abc import Callable
import re

from typing import TypedDict

from tokenizers import Tokenizer

from radiofrance.libs.embedding_model.encoder import cached_snapshot, default_model_cache


class TokenizerSettings(TypedDict):
    tokenizer_model_id: str
    tokenizer_revision: str
    document_prefix: str


def document_token_counter(strategy: TokenizerSettings) -> Callable[[str], int]:
    """Load the pinned local tokenizer once; count prefix and special tokens with no truncation.

    The cache is read-only. Missing files fail rather than downloading a model or
    silently using a different revision. No inference libraries are imported.
    """
    snapshot = cached_snapshot(default_model_cache(), strategy['tokenizer_model_id'],
                               strategy['tokenizer_revision'])
    tokenizer = Tokenizer.from_file(str(snapshot / 'tokenizer.json'))
    tokenizer.no_truncation()
    tokenizer.no_padding()

    def count(text: str) -> int:
        """Return the actual length of one complete embedding document input."""
        return len(tokenizer.encode(strategy['document_prefix'] + text, add_special_tokens=True).ids)

    return count


def truncate_document(text: str, limit: int, count: Callable[[str], int]) -> str:
    """Retain a bounded text prefix, preferring whitespace over cutting a word.

    The counter includes the frozen document prefix and special tokens. Never
    decode/re-encode token IDs or modify the source transcript. A word longer
    than the entire budget falls back to a Unicode character boundary.
    """
    text = text.strip()
    if count(text) <= limit:
        return text
    boundaries = [match.start() for match in re.finditer(r'\s+', text) if match.start() > 0]
    if not boundaries or count(text[:boundaries[0]]) > limit:
        boundaries = list(range(1, len(text) + 1))
    low, high, fit = 0, len(boundaries) - 1, 0
    while low <= high:
        middle = (low + high) // 2
        if count(text[:boundaries[middle]].rstrip()) <= limit:
            fit = boundaries[middle]
            low = middle + 1
        else:
            high = middle - 1
    result = text[:fit].rstrip()
    if not result or count(result) > limit:
        raise ValueError('No nonempty embedding input fits the formatted token ceiling')
    return result
