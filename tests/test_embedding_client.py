"""Test remote model compatibility, ordered concurrency and failure propagation."""

import asyncio
import json
import os
from typing import TypedDict
import unittest
from unittest.mock import patch

import numpy as np
from numpy.typing import NDArray
import tritonclient.grpc as grpc

from radiofrance.libs.embedding_client.client import (ClientSettings, TritonEmbeddingClient,
    load_client_settings, server_identity)
from radiofrance.libs.radiofrance.embedding_config import load_embedding_config


class Parameter(TypedDict):
    string_value: str


class Tensor(TypedDict):
    name: str
    data_type: str
    dims: list[str]


class ModelConfig(TypedDict):
    max_batch_size: int
    parameters: dict[str, Parameter]
    input: list[Tensor]
    output: list[Tensor]


class ConfigResponse(TypedDict):
    config: ModelConfig


def configuration() -> ConfigResponse:
    """Advertise the same int64-as-string tensor dimensions as Triton's gRPC JSON."""
    return {'config': {'max_batch_size': 4, 'parameters': {'embedding_configuration': {
        'string_value': json.dumps(server_identity(load_embedding_config()))}},
        'input': [{'name': 'TEXT', 'data_type': 'TYPE_STRING', 'dims': ['1']}],
        'output': [{'name': 'EMBEDDINGS', 'data_type': 'TYPE_FP32', 'dims': ['256']}]}}


class FakeResponse:
    def __init__(self, output: NDArray[np.float32]) -> None:
        """Keep the tensor returned by a simulated inference request."""
        self.output = output

    def as_numpy(self, name: str) -> NDArray[np.float32]:
        """Expose the same named tensor interface as the NVIDIA client."""
        assert name == 'EMBEDDINGS'
        return self.output


class FakeServer:
    def __init__(self) -> None:
        """Track active requests, cancellation and connection cleanup."""
        self.config = configuration()
        self.ready = True
        self.closed = False
        self.active = 0
        self.peak = 0
        self.requests = 0
        self.cancelled = 0
        self.fail = False

    async def is_server_ready(self) -> bool:
        """Report simulated server readiness."""
        return self.ready

    async def is_model_ready(self, name: str, *, model_version: str) -> bool:
        """Check the requested model/version and report readiness."""
        assert (name, model_version) == ('embedding', '1')
        return self.ready

    async def get_model_config(self, name: str, *, model_version: str, as_json: bool) -> ConfigResponse:
        """Return model compatibility and batching information."""
        return self.config

    async def close(self) -> None:
        """Record that the transport has been closed."""
        self.closed = True

    async def infer(self, name: str, *, model_version: str, inputs: list[grpc.InferInput],
                    request_id: str, outputs: list[grpc.InferRequestedOutput]) -> FakeResponse:
        """Complete requests out of order, or simulate a server failure."""
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.requests += 1
        start = int(request_id)
        try:
            if self.fail:
                if start == 0:
                    await asyncio.sleep(0.001)
                    raise RuntimeError('Simulated server failure')
                await asyncio.sleep(10)
            else:
                await asyncio.sleep(0.005 if start == 0 else 0.001)
            count = inputs[0].shape()[0]
            vectors = np.zeros((count, 256), dtype=np.float32)
            for index in range(count):
                vectors[index, start + index] = 1.0
            return FakeResponse(vectors)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.active -= 1


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_requests_preserve_order_and_server_limit(self) -> None:
        """Concurrent responses remain aligned with input order and batching bounds."""
        server = FakeServer()
        settings = ClientSettings(concurrency=3, request_batch_size=2)
        with self.assertLogs('radiofrance.libs.embedding_client.client', level='INFO') as logs, \
             patch('radiofrance.libs.embedding_client.client.aio.InferenceServerClient', return_value=server):
            async with TritonEmbeddingClient(load_embedding_config(), settings) as client:
                vectors = await client.encode_formatted([f'text {i}' for i in range(11)])
                self.assertEqual(client.max_batch_size, 4)
        self.assertEqual(np.argmax(vectors, axis=1).tolist(), list(range(11)))
        self.assertIn('Submitting 11 texts to Triton', '\n'.join(logs.output))
        self.assertIn('Received and validated 11 vectors', '\n'.join(logs.output))
        self.assertNotIn('text 0', '\n'.join(logs.output))
        self.assertEqual(server.requests, 6)
        self.assertEqual(server.peak, 3)
        self.assertTrue(server.closed)

    async def test_concurrency_bound_is_shared_across_calls(self) -> None:
        """Overlapping callers cannot multiply the connection's in-flight limit."""
        server = FakeServer()
        with patch('radiofrance.libs.embedding_client.client.aio.InferenceServerClient', return_value=server):
            async with TritonEmbeddingClient(load_embedding_config(), ClientSettings(concurrency=2)) as client:
                await asyncio.gather(client.encode_formatted(['one'] * 5),
                                     client.encode_formatted(['two'] * 5))
        self.assertEqual(server.requests, 10)
        self.assertEqual(server.peak, 2)

    async def test_incompatible_identity_is_rejected_before_inference(self) -> None:
        """A reachable server cannot substitute another vector-compatible profile."""
        for field, value in [('revision', '0' * 40), ('precision', 'bfloat16'),
                             ('dimensions', 768), ('normalized', False), ('max_tokens', 512),
                             ('model_id', 'another/model')]:
            server = FakeServer()
            advertised: dict[str, object] = dict(server_identity(load_embedding_config()))
            advertised[field] = value
            server.config['config']['parameters']['embedding_configuration']['string_value'] = json.dumps(advertised)
            with self.subTest(field=field), patch(
                    'radiofrance.libs.embedding_client.client.aio.InferenceServerClient', return_value=server):
                with self.assertRaisesRegex(ValueError, 'identity differs'):
                    async with TritonEmbeddingClient(load_embedding_config()):
                        self.fail('Should not connect to incompatible model')
            self.assertEqual(server.requests, 0)
            self.assertTrue(server.closed)

    async def test_not_ready_or_oversized_batch_fails_on_connection(self) -> None:
        """Readiness and advertised batch limits are checked before submitting work."""
        for ready, batch, expected in [(False, 1, RuntimeError), (True, 5, ValueError)]:
            server = FakeServer()
            server.ready = ready
            with patch('radiofrance.libs.embedding_client.client.aio.InferenceServerClient', return_value=server):
                with self.assertRaises(expected):
                    async with TritonEmbeddingClient(load_embedding_config(), ClientSettings(request_batch_size=batch)):
                        self.fail('Should reject server or batch size')
            self.assertTrue(server.closed)

    async def test_failure_cancels_requests_without_retry(self) -> None:
        """A server failure leaves no background workers or partial returned results."""
        server = FakeServer()
        server.fail = True
        with self.assertLogs('radiofrance.libs.embedding_client.client', level='INFO') as logs, \
             patch('radiofrance.libs.embedding_client.client.aio.InferenceServerClient', return_value=server):
            async with TritonEmbeddingClient(load_embedding_config(), ClientSettings(concurrency=3)) as client:
                with self.assertRaises(ExceptionGroup):
                    await client.encode_formatted(['one', 'two', 'three', 'four'])
                self.assertEqual(server.active, 0)
                self.assertEqual(server.requests, 3)
                self.assertEqual(server.cancelled, 2)
        self.assertIn('Submitting 4 texts', '\n'.join(logs.output))
        self.assertNotIn('Received and validated', '\n'.join(logs.output))
        self.assertTrue(server.closed)

    async def test_invalid_response_is_rejected(self) -> None:
        """Wrong shape, dtype, normalization or finite values cannot reach a caller."""
        invalid = [None, np.zeros((1, 255), dtype=np.float32),
                   np.ones((1, 256), dtype=np.float64),
                   np.ones((1, 256), dtype=np.float32),
                   np.full((1, 256), np.nan, dtype=np.float32)]
        for output in invalid:
            server = FakeServer()
            with self.subTest(output=type(output).__name__), patch(
                    'radiofrance.libs.embedding_client.client.aio.InferenceServerClient', return_value=server), \
                 patch.object(FakeResponse, 'as_numpy', return_value=output):
                async with TritonEmbeddingClient(load_embedding_config()) as client:
                    with self.assertRaises(ExceptionGroup):
                        await client.encode_formatted(['one'])
            self.assertTrue(server.closed)

    async def test_invalid_text_and_empty_selection_send_no_requests(self) -> None:
        """Empty selections and rejected text do not trigger remote inference."""
        server = FakeServer()
        with patch('radiofrance.libs.embedding_client.client.aio.InferenceServerClient', return_value=server):
            async with TritonEmbeddingClient(load_embedding_config()) as client:
                self.assertEqual(await client.encode_formatted([]), [])
                with self.assertRaises(ValueError):
                    await client.encode_formatted([' '])
                with self.assertRaises(ValueError):
                    await client.encode_formatted('one document')
        self.assertEqual(server.requests, 0)

    def test_runtime_environment_is_separate_from_identity(self) -> None:
        """Reject invalid endpoints and scheduling options without opening a connection."""
        with patch.dict(os.environ, {'RF_EMBEDDING_ENDPOINT': 'p50:8093',
                                   'RF_EMBEDDING_CONCURRENCY': '2',
                                   'RF_EMBEDDING_REQUEST_BATCH_SIZE': '4'}):
            self.assertEqual(load_client_settings(), ClientSettings('p50:8093', 2, 4))
        for endpoint in ('http://host:8001', 'host', 'user:password@host:8001', 'host:8001/path'):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                ClientSettings(endpoint=endpoint)
        with self.assertRaises(ValueError):
            ClientSettings(concurrency=0)
