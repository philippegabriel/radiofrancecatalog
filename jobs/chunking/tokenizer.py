"""Count exact formatted inputs with a cached tokenizer, without model weights."""

from collections.abc import Callable

from tokenizers import Tokenizer

from chunking.strategy import TokenChunkStrategy
from radiofrance.libs.embedding_model.encoder import cached_snapshot, default_model_cache


def document_token_counter(strategy: TokenChunkStrategy) -> Callable[[str], int]:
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
