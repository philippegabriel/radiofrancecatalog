"""Check the retained local query encoder without loading weights or ML libraries."""

import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from radiofrance.libs.embedding_model import encoder as model
from radiofrance.libs.radiofrance.embedding_config import load_embedding_config


class QueryModelTests(unittest.TestCase):
    def snapshot(self, root: Path) -> Path:
        """Create a Hub snapshot whose required files point to shared blobs."""
        repository = root / ('models--' + model.MODEL_ID.replace('/', '--'))
        snapshot = repository / 'snapshots' / model.MODEL_REVISION
        snapshot.mkdir(parents=True)
        blobs = repository / 'blobs'
        blobs.mkdir()
        (blobs / 'fixture').write_text('fixture')
        for name in ('model.safetensors', 'config.json', 'tokenizer.json', 'modules.json', 'chat_template.jinja'):
            (snapshot / name).symlink_to('../../blobs/fixture')
        return snapshot

    def test_query_profile_matches_default_corpus(self) -> None:
        """Moving the encoder must preserve the existing query/vector contract."""
        with patch.dict(os.environ, {'RF_EMBEDDING_CONFIG': ''}):
            expected = load_embedding_config()
        self.assertEqual((model.MODEL_ID, model.MODEL_REVISION, model.DIMENSIONS,
                          model.QUERY_PREFIX, model.DOCUMENT_PREFIX, model.MAX_TOKENS),
                         (expected['model_id'], expected['revision'], expected['dimensions'],
                          expected['query_prefix'], expected['document_prefix'], expected['max_tokens']))

    def test_cache_links_and_missing_files(self) -> None:
        """Accept shared Hub blobs and fail clearly on absent or broken snapshots."""
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            with self.assertRaisesRegex(ValueError, 'hf download'):
                model.verify_model(cache)
            snapshot = self.snapshot(cache)
            self.assertEqual(model.cached_snapshot(cache), snapshot)
            model.verify_model(cache)
            (snapshot / 'config.json').unlink()
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                model.verify_model(cache)

    def test_invalid_query_vector_rejected(self) -> None:
        """Keep malformed query vectors out of PostgreSQL similarity queries."""
        model.validate_vector([1.0] + [0.0] * 255)
        for vector in ([0.0] * 256, [1.0], [math.nan] * 256):
            with self.subTest(vector=vector[:1]), self.assertRaises(ValueError):
                model.validate_vector(vector)

    def test_overlength_input_is_rejected_without_inference(self) -> None:
        """Preserve explicit token-limit rejection in the local query encoder."""
        torch, sentence = MagicMock(), MagicMock()
        sentence.SentenceTransformer.return_value.tokenizer.return_value = {'input_ids': [[0] * (model.MAX_TOKENS + 1)]}
        with patch.object(model.importlib, 'import_module', side_effect=[torch, sentence]):
            encoder = model.SentenceEncoder(Path('/unused'), 1, 4)
            with self.assertRaisesRegex(ValueError, 'token limit'):
                encoder.encode_formatted(['query'])
        sentence.SentenceTransformer.return_value.encode.assert_not_called()


if __name__ == '__main__':
    unittest.main()
