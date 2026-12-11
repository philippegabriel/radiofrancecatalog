"""Verify token bounds, exact formatting and preservation of whole segments."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from chunking.chunk_json_to_csv import chunk_text, make_chunks
from chunking.strategy import TokenChunkStrategy, token_chunk_strategy, validate_token_strategy
from radiofrance.libs.embedding_model.tokenizer import document_token_counter, truncate_document
from jobs.chunking.test.fixtures import tokenizer_cache
from radiofrance.libs.radiofrance.embedding_config import load_embedding_config
from radiofrance.libs.radiofrance.types import TranscriptSegment


def segment(text: str, start: float = 0) -> TranscriptSegment:
    """Return an ordered segment with its speaker and original time range."""
    return {'text': text, 'start': start, 'end': start + 1, 'speaker': 'SPEAKER_01'}


class TokenChunksTests(unittest.TestCase):
    def setUp(self) -> None:
        """Use a real Rust tokenizer with a small local vocabulary and no model weights."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cache = tokenizer_cache(Path(temporary.name))
        environment = patch.dict(os.environ, {'HF_HUB_CACHE': str(cache), 'RF_EMBEDDING_CONFIG': ''})
        environment.start()
        self.addCleanup(environment.stop)
        self.strategy = token_chunk_strategy(load_embedding_config())
        self.count = document_token_counter(self.strategy)

    def test_counts_full_input_without_padding_or_truncation(self) -> None:
        """Include prefix, BOS and EOS; ignore serialized padding and truncation."""
        self.assertEqual(self.count('bonjour'), 9)
        self.assertEqual(self.count('bonjour ' * 400), 408)
        changed: TokenChunkStrategy = {**self.strategy, 'document_prefix': 'extra words '}
        self.assertEqual(document_token_counter(changed)('bonjour'), 5)

    def test_exact_limit_and_one_over_preserve_segment_indices(self) -> None:
        """Flush before exceeding the ceiling, retaining every nonempty segment exactly once."""
        segments = [segment(''), segment('un deux trois', 1), segment('quatre cinq', 2),
                    segment('six', 3), segment('日本語 中文 français', 4)]
        chunks = make_chunks(segments, count_tokens=self.count, max_tokens=13, episode_id=42)
        self.assertEqual([[seq for seq, _ in chunk] for chunk in chunks], [[1, 2], [3, 4]])
        self.assertEqual(self.count(chunk_text(chunks[0])), 13)
        self.assertTrue(all(self.count(chunk_text(chunk)) <= 13 for chunk in chunks))
        self.assertEqual([item for chunk in chunks for item in chunk], list(enumerate(segments))[1:])

    def test_oversized_segment_is_actionable_and_not_truncated(self) -> None:
        """Reject a segment whose complete formatted input cannot fit in one chunk."""
        with self.assertRaisesRegex(ValueError, 'Episode 42, segment 1: 14 tokens.*limit 13'):
            make_chunks([segment('ok'), segment('un deux trois quatre cinq six')],
                        count_tokens=self.count, max_tokens=13, episode_id=42)

    def test_greedy_token_capacity_controls_tail(self) -> None:
        """Retain a short tail only when adding it would exceed the token capacity."""
        segments = [segment('long ' * 201), segment('tail', 1)]
        fitting = make_chunks(segments, count_tokens=self.count, max_tokens=210)
        blocked = make_chunks(segments, count_tokens=self.count, max_tokens=209)
        self.assertEqual(len(fitting), 1)
        self.assertEqual(len(blocked), 2)
        self.assertEqual(self.count(chunk_text(fitting[0])), 210)

    def test_token_grouping_has_no_character_target(self) -> None:
        """Continue past a thousand characters until the exact token ceiling is full."""
        segments = [segment('a' * 1500), segment('b' * 1500, 1)]
        chunks = make_chunks(segments, count_tokens=self.count, max_tokens=12)
        self.assertEqual(len(chunks), 1)
        self.assertGreater(len(chunk_text(chunks[0])), 3000)

    def test_oversized_singleton_preserves_bounds_and_does_not_absorb_neighbors(self) -> None:
        """Keep the original singleton for request-time truncation without changing its source."""
        segments = [segment('before'), segment('word ' * 10, 1), segment('after', 2)]
        chunks = make_chunks(segments, count_tokens=self.count, max_tokens=12, oversized_policy='singleton')
        self.assertEqual([[seq for seq, _ in chunk] for chunk in chunks], [[0], [1], [2]])
        self.assertEqual(chunks[1][0][1], segments[1])
        truncated = truncate_document(segments[1]['text'], 12, self.count)
        self.assertEqual(self.count(truncated), 12)
        self.assertTrue(segments[1]['text'].startswith(truncated))
        self.assertLess(len(truncated), len(segments[1]['text'].strip()))

    def test_truncation_keeps_words_and_supports_unicode_character_fallback(self) -> None:
        """Prefer a word boundary and never cut bytes or allow silent overflow."""
        count = lambda text: len(text) + 2
        self.assertEqual(truncate_document('bonjour monde entier', 16, count), 'bonjour monde')
        self.assertEqual(truncate_document('étéétéété', 6, count), 'étéé')
        with self.assertRaisesRegex(ValueError, 'No nonempty'):
            truncate_document('bonjour', 2, count)

    def test_missing_pinned_tokenizer_fails_offline(self) -> None:
        """Never substitute another revision or fetch from the network."""
        with patch.dict(os.environ, {'HF_HUB_CACHE': '/nonexistent/radiofrance-tokenizer-cache'}):
            with self.assertRaisesRegex(ValueError, 'not cached'):
                document_token_counter(self.strategy)

    def test_strategy_distinguishes_limits_and_formats(self) -> None:
        """Boundaries depend on the tokenizer identity, exact format and requested cap."""
        identity = load_embedding_config()
        self.assertNotEqual(self.strategy, token_chunk_strategy(identity, 256))
        identity['document_prefix'] = 'different prefix '
        self.assertNotEqual(self.strategy, token_chunk_strategy(identity))
        self.assertEqual(validate_token_strategy(dict(self.strategy)), self.strategy)
        with self.assertRaisesRegex(ValueError, 'positive'):
            token_chunk_strategy(identity, 0)
        with self.assertRaisesRegex(ValueError, 'model limit'):
            token_chunk_strategy(identity, identity['max_tokens'] + 1)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            validate_token_strategy({'name': 'segment-characters', 'version': 1})


if __name__ == '__main__':
    unittest.main()
