"""Describe the token-bounded segment strategy without importing model libraries."""

from typing import TypedDict, cast

from radiofrance.libs.radiofrance.embedding_config import EmbeddingIdentity

TARGET_SIZE = 1000
MIN_SIZE = 300
MAX_TOKENS = 384


class TokenChunkStrategy(TypedDict):
    name: str
    version: int
    target_size: int
    min_size: int
    max_tokens: int
    tokenizer_model_id: str
    tokenizer_revision: str
    document_prefix: str
    special_tokens: bool


def token_chunk_strategy(identity: EmbeddingIdentity, max_tokens: int = MAX_TOKENS) -> TokenChunkStrategy:
    """Freeze the exact tokenizer, input format and chunk ceiling for a new run."""
    if type(max_tokens) is not int or not 1 <= max_tokens <= identity['max_tokens']:
        raise ValueError('Chunk token ceiling must be positive and within the embedding model limit')
    return {'name': 'segment-tokens', 'version': 1, 'target_size': TARGET_SIZE,
            'min_size': MIN_SIZE, 'max_tokens': max_tokens,
            'tokenizer_model_id': identity['model_id'], 'tokenizer_revision': identity['revision'],
            'document_prefix': identity['document_prefix'], 'special_tokens': True}


def validate_token_strategy(configuration: dict[str, object]) -> TokenChunkStrategy:
    """Reject unsupported strategies; workers use frozen settings, never current env defaults."""
    if (configuration.get('name') != 'segment-tokens' or configuration.get('version') != 1
            or configuration.get('target_size') != TARGET_SIZE or configuration.get('min_size') != MIN_SIZE
            or configuration.get('special_tokens') is not True
            or type(configuration.get('max_tokens')) is not int
            or cast(int, configuration.get('max_tokens', 0)) < 1
            or any(not isinstance(configuration.get(key), str)
                   for key in ('tokenizer_model_id', 'tokenizer_revision', 'document_prefix'))
            or set(configuration) != set(TokenChunkStrategy.__annotations__)):
        raise ValueError('Run chunking strategy does not match this token-bounded implementation')
    return cast(TokenChunkStrategy, configuration)
