"""Verify the experimental packer before using its local measurements."""

import unittest
from compare_token_chunking import Piece, pack


def count(text: str) -> int:
    """Simulate an additive word tokenizer with two document-format tokens."""
    return len(text.split()) + 2


def segment(seq: int, text: str, start: float = 0, end: float = 10) -> Piece:
    """Create an original, timestamped source segment."""
    return {'seq': seq, 'text': text, 'start': start, 'end': end, 'fragment': False}


class PackingTests(unittest.TestCase):
    def test_order_exact_limit_and_no_character_target(self) -> None:
        """Long-character words still pack by tokens, retaining source order."""
        large_word = 'a' * 1100
        pieces = [segment(0, large_word + ' b'), segment(1, 'c d'), segment(2, 'e')]
        chunks, splits, extras = pack(pieces, count, 6)
        self.assertEqual([[piece['seq'] for piece in chunk] for chunk in chunks], [[0, 1], [2]])
        self.assertEqual(count(' '.join(piece['text'] for piece in chunks[0])), 6)
        self.assertEqual((splits, extras), (0, 0))

    def test_splitting_preserves_text_parent_and_timestamps(self) -> None:
        """Retain all text and original sequence, marking approximate fragment timing."""
        original = segment(17, 'one two three four five six seven eight nine ten', 10, 30)
        chunks, splits, extras = pack([original], count, 6)
        pieces = [piece for chunk in chunks for piece in chunk]
        self.assertEqual(' '.join(piece['text'] for piece in pieces), original['text'])
        self.assertTrue(all(piece['seq']==17 and piece['fragment'] for piece in pieces))
        self.assertTrue(all(count(' '.join(piece['text'] for piece in chunk))<=6 for chunk in chunks))
        self.assertEqual((splits, extras), (1, 2))
        self.assertEqual(pieces[0]['start'], 10)
        self.assertEqual(pieces[-1]['end'], 30)
        self.assertTrue(all(a['end'] <= b['start'] for a,b in zip(pieces,pieces[1:])))

    def test_bad_source_timestamps_are_not_silently_corrected(self) -> None:
        """Packing preserves malformed source timestamps for explicit duration exclusion."""
        original = segment(480, 'one two', 10, 9.9)
        chunks, _, _ = pack([original], count, 6)
        self.assertEqual(chunks[0][0]['start'], 10)
        self.assertEqual(chunks[0][0]['end'], 9.9)

    def test_transcript_reset_keeps_short_tails(self) -> None:
        """Separate transcript calls cannot combine their final chunks."""
        first, _, _ = pack([segment(0, 'one two')], count, 8)
        second, _, _ = pack([segment(0, 'three four')], count, 8)
        self.assertEqual(len(first)+len(second), 2)


if __name__ == '__main__':
    unittest.main()
