"""Load lightweight vector compatibility settings without importing ML libraries."""

from importlib.resources import files
import json
import os
from pathlib import Path
import re
from typing import TypedDict


class EmbeddingIdentity(TypedDict):
    model_id: str
    revision: str
    precision: str
    dimensions: int
    normalized: bool
    document_prefix: str
    query_prefix: str
    max_tokens: int


def validate_embedding_config(value: object) -> EmbeddingIdentity:
    """Validate supported vector settings and discard historical runtime metadata.

    The current database stores normalized vector(256) values and the worker uses
    FP32. Other dimensions, precisions and unpinned revisions fail before a run is
    created rather than silently recording settings the runtime cannot honour.
    """
    if not isinstance(value, dict):
        raise ValueError('Embedding configuration must be a JSON object')
    strings: dict[str, str] = {}
    for key in ('model_id', 'revision', 'precision', 'document_prefix', 'query_prefix'):
        item = value.get(key)
        if not isinstance(item, str):
            raise ValueError(f'Embedding configuration requires a string {key}')
        strings[key] = item
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', strings['model_id']):
        raise ValueError('model_id must be a Hugging Face owner/model identifier')
    if not re.fullmatch(r'[0-9a-f]{40}', strings['revision']):
        raise ValueError('revision must be a pinned 40-character commit ID')
    dimensions = value.get('dimensions')
    max_tokens = value.get('max_tokens')
    if type(dimensions) is not int or dimensions != 256:
        raise ValueError('The current database requires dimensions=256')
    if strings['precision'] != 'float32' or value.get('normalized') is not True:
        raise ValueError('The current embedding runtime requires float32 and normalized=true')
    if type(max_tokens) is not int or max_tokens < 1:
        raise ValueError('max_tokens must be a positive integer')
    return {'model_id': strings['model_id'], 'revision': strings['revision'],
            'precision': strings['precision'], 'dimensions': dimensions,
            'normalized': True, 'document_prefix': strings['document_prefix'],
            'query_prefix': strings['query_prefix'], 'max_tokens': max_tokens}


def load_embedding_config() -> EmbeddingIdentity:
    """Read RF_EMBEDDING_CONFIG or the packaged default at new-run creation time."""
    configured = os.environ.get('RF_EMBEDDING_CONFIG')
    text = (Path(configured).expanduser().read_text(encoding='utf-8') if configured else
            files('radiofrance').joinpath('config', 'embedding.json').read_text(encoding='utf-8'))
    value: object = json.loads(text)
    identity = validate_embedding_config(value)
    if not isinstance(value, dict) or set(value) != set(identity):
        raise ValueError('Embedding configuration must contain only vector compatibility settings')
    return identity
