"""Test model configuration validation and encoder settings without ML downloads."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from radiofrance.libs.embedding_model.encoder import SentenceEncoder
from radiofrance.libs.radiofrance.embedding_config import load_embedding_config, validate_embedding_config


class EmbeddingConfigTests(unittest.TestCase):
    def test_default_and_file_override(self) -> None:
        """Load vector identity from the packaged default or an explicit file."""
        with patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': ''}):
            expected = load_embedding_config()
        self.assertEqual(expected['dimensions'], 256)
        self.assertNotIn('threads', expected)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'model.json'
            path.write_text(json.dumps({**expected, 'max_tokens': 4096}))
            with patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': str(path)}):
                self.assertEqual(load_embedding_config()['max_tokens'], 4096)
                path.write_text(json.dumps({**expected, 'threads': 8}))
                with self.assertRaisesRegex(ValueError, 'compatibility settings'):
                    load_embedding_config()

    def test_invalid_or_unsupported_identity(self) -> None:
        """Reject unpinned models and settings incompatible with this database."""
        with patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': ''}):
            identity = load_embedding_config()
        for key, value in [('revision', 'main'), ('dimensions', 768), ('precision', 'bfloat16'),
                           ('normalized', False), ('max_tokens', 0), ('max_tokens', True)]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                validate_embedding_config({**identity, key: value})

    def test_encoder_honours_frozen_identity(self) -> None:
        """Apply frozen formatting and token settings instead of runtime defaults."""
        with patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': ''}):
            identity = load_embedding_config()
        identity.update(document_prefix='document: ', max_tokens=512)
        torch = MagicMock()
        sentence = MagicMock()
        model = sentence.SentenceTransformer.return_value
        model.tokenizer.return_value = {'input_ids': [[1, 2, 3]]}
        model.encode.return_value.tolist.return_value = [[1.0] + [0.0] * 255]
        with patch('radiofrance.libs.embedding_model.encoder.importlib.import_module', side_effect=[torch, sentence]):
            encoder = SentenceEncoder(Path('/unused'), 2, 3, identity=identity)
            encoder.encode(['example'])
        self.assertEqual(model.max_seq_length, 512)
        self.assertEqual(model.encode.call_args.args[0], ['document: example'])
        self.assertEqual(model.encode.call_args.kwargs['truncate_dim'], 256)
