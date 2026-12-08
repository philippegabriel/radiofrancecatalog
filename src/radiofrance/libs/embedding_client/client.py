"""Bounded asynchronous Triton inference for already formatted document texts."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
import json
import logging
import os
import time
from types import TracebackType
from typing import Self, TypedDict, cast
from urllib.parse import urlsplit

import numpy as np
from numpy.typing import NDArray
import tritonclient.grpc as grpc
import tritonclient.grpc.aio as aio

from radiofrance.libs.radiofrance.embedding_config import EmbeddingIdentity

LOGGER = logging.getLogger(__name__)
MODEL_NAME = 'embedding'
MODEL_VERSION = '1'
type Vectors = list[list[float]]


class ServerIdentity(TypedDict):
    model_id: str
    revision: str
    precision: str
    dimensions: int
    normalized: bool
    max_tokens: int


@dataclass(frozen=True)
class ClientSettings:
    """Transport and scheduling options; these do not identify compatible vectors."""

    endpoint: str = 'embeddingserver:8001'
    concurrency: int = 8
    request_batch_size: int = 1

    def __post_init__(self) -> None:
        """Require an explicit gRPC host:port and positive scheduling bounds."""
        address = urlsplit('//' + self.endpoint)
        if (not address.hostname or address.port is None or not 1 <= address.port <= 65535
                or address.username is not None or address.password is not None
                or address.path or address.query or address.fragment):
            raise ValueError('RF_EMBEDDING_ENDPOINT must be a gRPC host:port without a URL scheme')
        if type(self.concurrency) is not int or self.concurrency < 1:
            raise ValueError('RF_EMBEDDING_CONCURRENCY must be a positive integer')
        if type(self.request_batch_size) is not int or self.request_batch_size < 1:
            raise ValueError('RF_EMBEDDING_REQUEST_BATCH_SIZE must be a positive integer')


def load_client_settings() -> ClientSettings:
    """Read endpoint and bounded request scheduling from the task environment."""
    return ClientSettings(endpoint=os.environ.get('RF_EMBEDDING_ENDPOINT', 'embeddingserver:8001'),
        concurrency=int(os.environ.get('RF_EMBEDDING_CONCURRENCY', '8')),
        request_batch_size=int(os.environ.get('RF_EMBEDDING_REQUEST_BATCH_SIZE', '1')))


def server_identity(identity: EmbeddingIdentity) -> ServerIdentity:
    """Compare inference identity only; document/query formatting stays client-side."""
    return {'model_id': identity['model_id'], 'revision': identity['revision'],
            'precision': identity['precision'], 'dimensions': identity['dimensions'],
            'normalized': identity['normalized'], 'max_tokens': identity['max_tokens']}


def validate_server(configuration: object, identity: EmbeddingIdentity) -> int:
    """Require the expected model identity, tensor contract and a positive batch limit."""
    try:
        if not isinstance(configuration, dict):
            raise ValueError('Missing server configuration')
        config = configuration['config']
        advertised = json.loads(config['parameters']['embedding_configuration']['string_value'])
        # Comparing JSON representations also distinguishes true from 1 and 256 from 256.0.
        if json.dumps(advertised, sort_keys=True) != json.dumps(server_identity(identity), sort_keys=True):
            raise ValueError('Server embedding identity differs from the processing run')
        batch_limit = config['max_batch_size']
        if type(batch_limit) is not int or batch_limit < 1:
            raise ValueError('Server must advertise a positive maximum batch size')
        inputs = config['input']
        outputs = config['output']
        if (len(inputs) != 1 or inputs[0]['name'] != 'TEXT'
                or inputs[0]['data_type'] != 'TYPE_STRING'
                or [str(dim) for dim in inputs[0]['dims']] != ['1']
                or len(outputs) != 1 or outputs[0]['name'] != 'EMBEDDINGS'
                or outputs[0]['data_type'] != 'TYPE_FP32'
                or [str(dim) for dim in outputs[0]['dims']] != [str(identity['dimensions'])]):
            raise ValueError('Server embedding tensor contract differs from the client')
        return batch_limit
    except (KeyError, TypeError, IndexError, AttributeError) as error:
        raise ValueError('Malformed Triton model configuration') from error


class TritonEmbeddingClient:
    """One gRPC connection per async context, shared by bounded concurrent requests.

    Call from one event loop. The caller owns text formatting and database
    transactions. No models, tokenizers, filesystem caches or retries live here.
    """

    def __init__(self, identity: EmbeddingIdentity, settings: ClientSettings | None = None) -> None:
        """Keep the run's frozen identity and transport settings without connecting."""
        self.identity = identity.copy()
        self.settings = settings if settings is not None else load_client_settings()
        self._client: aio.InferenceServerClient | None = None
        self.max_batch_size = 0
        self._slots = asyncio.Semaphore(self.settings.concurrency)

    async def __aenter__(self) -> Self:
        """Connect, check readiness and validate the exact pinned model before inference."""
        if self._client is not None:
            raise RuntimeError('Embedding client is already open')
        client = aio.InferenceServerClient(url=self.settings.endpoint)
        self._client = client
        try:
            LOGGER.info('Checking embedding server at %s', self.settings.endpoint)
            if not await client.is_server_ready() or not await client.is_model_ready(
                    MODEL_NAME, model_version=MODEL_VERSION):
                raise RuntimeError('Triton embedding server is not ready')
            configuration = await client.get_model_config(MODEL_NAME,
                model_version=MODEL_VERSION, as_json=True)
            self.max_batch_size = validate_server(configuration, self.identity)
            if self.settings.request_batch_size > self.max_batch_size:
                raise ValueError('Request batch size exceeds the embedding server maximum')
        except BaseException:
            await client.close()
            self._client = None
            raise
        LOGGER.info('Embedding server ready; maximum batch %s, concurrency %s',
                    self.max_batch_size, self.settings.concurrency)
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None,
                        exc: BaseException | None, traceback: TracebackType | None) -> None:
        """Close the connection after success, cancellation or inference failure."""
        client, self._client = self._client, None
        if client is not None:
            await client.close()

    async def encode_formatted(self, texts: Sequence[str]) -> Vectors:
        """Return ordered FP32 vectors while keeping a bounded worker pool busy.

        Validate each returned batch before exposing results. Any failed request
        cancels the other workers and propagates; this method returns no partial
        vector set and never retries. The caller decides when to commit results.
        """
        client = self._client
        if client is None:
            raise RuntimeError('Use the embedding client inside an async context')
        if isinstance(texts, str) or any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ValueError('Embedding inputs must be nonblank strings')
        if not texts:
            return []
        LOGGER.info('Submitting %s texts to Triton at %s (request batch %s, concurrency %s)',
                    len(texts), self.settings.endpoint, self.settings.request_batch_size,
                    self.settings.concurrency)
        started = time.monotonic()
        size = self.settings.request_batch_size
        offsets = iter(range(0, len(texts), size))
        vectors: list[list[float] | None] = [None] * len(texts)

        async def worker() -> None:
            """Take the next batch immediately after each response; retain input order."""
            for start in offsets:
                batch = texts[start:start + size]
                tensor = grpc.InferInput('TEXT', [len(batch), 1], 'BYTES')
                tensor.set_data_from_numpy(np.asarray([[text] for text in batch], dtype=object))
                async with self._slots:
                    response = await client.infer(MODEL_NAME, model_version=MODEL_VERSION,
                        inputs=[tensor], request_id=str(start),
                        outputs=[grpc.InferRequestedOutput('EMBEDDINGS')])
                if response is None:
                    raise ValueError('Server returned no embedding response')
                output = response.as_numpy('EMBEDDINGS')
                if (output is None or output.shape != (len(batch), self.identity['dimensions'])
                        or output.dtype != np.float32 or not np.isfinite(output).all()
                        or not np.allclose(np.linalg.norm(output, axis=1), 1.0, atol=0.0001, rtol=0)):
                    raise ValueError('Server returned invalid FP32 normalized embedding vectors')
                typed_output = cast(NDArray[np.float32], output)
                vectors[start:start + len(batch)] = cast(Vectors, typed_output.tolist())

        requests = (len(texts) + size - 1) // size
        async with asyncio.TaskGroup() as group:
            for _ in range(min(self.settings.concurrency, requests)):
                group.create_task(worker())
        if any(vector is None for vector in vectors):
            raise RuntimeError('Embedding response set is incomplete')
        elapsed = time.monotonic() - started
        LOGGER.info('Received and validated %s vectors in %.2fs (inference round trip; excludes database commits)',
                    len(vectors), elapsed)
        return [vector for vector in vectors if vector is not None]
