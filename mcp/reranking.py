"""Optional offline Qwen reranking, loaded only when explicitly requested."""
import importlib
from pathlib import Path
from threading import Lock
from collections.abc import Callable
from typing import Any

MODEL_ID = 'Qwen/Qwen3-Reranker-0.6B'
MODEL_REVISION = 'e61197ed45024b0ed8a2d74b80b4d909f1255473'


class QwenReranker:
    """Keep one lazy CPU FP32 model; serialize scoring to bound memory and CPU use."""

    def __init__(self, cache: Path) -> None:
        self.cache = cache
        self.model: Any = None
        self.lock = Lock()

    def score(self, query: str, documents: list[str],
              progress: Callable[[int], None]) -> list[float]:
        """Score title/snippet pairs, reporting every completed candidate; never download."""
        with self.lock:
            if self.model is None:
                snapshot = self.cache / ('models--' + MODEL_ID.replace('/', '--')) / 'snapshots' / MODEL_REVISION
                if not (snapshot / 'model.safetensors').is_file():
                    raise ValueError(f'Reranker is not cached. Run hf download {MODEL_ID} --revision {MODEL_REVISION}')
                sentence = importlib.import_module('sentence_transformers')
                torch = importlib.import_module('torch')
                self.model = sentence.CrossEncoder(str(snapshot), device='cpu',
                    local_files_only=True, model_kwargs={'dtype': torch.float32}, max_length=8192)
            scores: list[float] = []
            for index, document in enumerate(documents, 1):
                scores.append(float(self.model.predict([(query, document)], batch_size=1,
                                                        show_progress_bar=False)[0]))
                progress(index)
            return scores
