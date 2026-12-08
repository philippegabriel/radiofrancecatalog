"""Preserve the offline FP32 query encoder independently of pipeline inference."""

import importlib
import math
import os
from pathlib import Path
from typing import cast

from radiofrance.libs.radiofrance.embedding_config import EmbeddingIdentity

MODEL_ID = 'google/embeddinggemma-2'
MODEL_REVISION = '914f7f89142e33e77833254d9c9b90c3cef7303b'
DIMENSIONS = 256
DOCUMENT_PREFIX = 'title: none | text: '
QUERY_PREFIX = 'task: search result | query: '
MAX_TOKENS = 8192


def default_model_cache() -> Path:
    """Return the standard Hub cache, honoring HF_HUB_CACHE, HF_HOME and XDG_CACHE_HOME."""
    home = Path(os.environ.get('HF_HOME', str(Path(os.environ.get('XDG_CACHE_HOME', str(Path.home() / '.cache'))) / 'huggingface')))
    return Path(os.environ.get('HF_HUB_CACHE', str(home / 'hub'))).expanduser()


def cached_snapshot(cache: Path, model_id: str = MODEL_ID, revision: str = MODEL_REVISION) -> Path:
    """Find the exact revision downloaded by hf, without downloading or writing cache data."""
    repository = cache / ('models--' + model_id.replace('/', '--'))
    snapshot = repository / 'snapshots' / revision
    if not snapshot.is_dir() or not snapshot.resolve().is_relative_to(repository.resolve()):
        raise ValueError(f'Model revision is not cached in {cache}. Run hf download {model_id} --revision {revision}')
    return snapshot


def verify_model(cache: Path, model_id: str = MODEL_ID, revision: str = MODEL_REVISION) -> None:
    """Check that the pinned model snapshot contains the required local files."""
    snapshot = cached_snapshot(cache, model_id, revision)
    required = ('model.safetensors', 'config.json', 'tokenizer.json', 'modules.json')
    if model_id == MODEL_ID:
        required += ('chat_template.jinja',)
    if not all((snapshot / name).is_file() for name in required):
        raise ValueError('Model snapshot is incomplete; run hf download again')


def validate_vector(vector: list[float]) -> None:
    """Reject nonfinite, wrongly sized, zero or unnormalized output vectors."""
    if len(vector) != DIMENSIONS or any(type(x) not in (int, float) or not math.isfinite(x) for x in vector):
        raise ValueError('Expected 256 finite embedding coordinates')
    if abs(sum(x*x for x in vector) - 1) > 1e-4:
        raise ValueError('Embedding is not unit-normalized')


class SentenceEncoder:
    """Load Google's text-only FP32 model once on CPU or CUDA, offline."""

    def __init__(self, directory: Path, batch_size: int, threads: int, device: str = 'cpu',
                 *, identity: EmbeddingIdentity | None = None) -> None:
        torch = importlib.import_module('torch')
        sentence = importlib.import_module('sentence_transformers')
        torch.set_num_threads(threads)
        torch.set_num_interop_threads(1)
        if device == 'cuda':
            if not torch.cuda.is_available():
                raise RuntimeError('CUDA is unavailable; refusing to fall back to CPU')
            torch.backends.cuda.matmul.allow_tf32 = False
            torch.backends.cudnn.allow_tf32 = False
            torch.set_float32_matmul_precision('highest')
        config_kwargs = ({'vision_config': None, 'audio_config': None}
                         if identity is None or identity['model_id'] == MODEL_ID else {})
        self.model = sentence.SentenceTransformer(str(directory), device=device, local_files_only=True,
            config_kwargs=config_kwargs, model_kwargs={'dtype': torch.float32})
        self.batch_size = batch_size
        self.max_tokens = identity['max_tokens'] if identity else MAX_TOKENS
        self.dimensions = identity['dimensions'] if identity else DIMENSIONS
        self.document_prefix = identity['document_prefix'] if identity else DOCUMENT_PREFIX
        self.model.max_seq_length = self.max_tokens

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Apply the document prefix, reject overlength inputs, truncate and normalize."""
        formatted = [self.document_prefix + text for text in texts]
        return self.encode_formatted(formatted)

    def encode_formatted(self, formatted: list[str]) -> list[list[float]]:
        """Encode explicitly formatted documents or queries without adding another prefix."""
        lengths = [len(tokens) for tokens in self.model.tokenizer(formatted, truncation=False)['input_ids']]
        if any(length > self.max_tokens for length in lengths):
            raise ValueError('Chunk exceeds model token limit; refusing silent truncation')
        return cast(list[list[float]], self.model.encode(formatted, batch_size=self.batch_size,
            truncate_dim=self.dimensions, normalize_embeddings=True, show_progress_bar=False).tolist())
