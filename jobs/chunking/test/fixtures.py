"""Small offline tokenizer fixtures; tests never download Google's model."""

from pathlib import Path

from tokenizers import Tokenizer, models, pre_tokenizers, processors

from radiofrance.libs.embedding_model.encoder import MODEL_ID, MODEL_REVISION


def tokenizer_cache(root: Path) -> Path:
    """Create a tiny deterministic Hub-shaped cache with prefix and special tokens."""
    snapshot = root / ('models--' + MODEL_ID.replace('/', '--')) / 'snapshots' / MODEL_REVISION
    snapshot.mkdir(parents=True)
    tokenizer = Tokenizer(models.WordLevel({'[UNK]': 0, '[BOS]': 1, '[EOS]': 2}, unk_token='[UNK]'))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    tokenizer.post_processor = processors.TemplateProcessing(single='[BOS] $A [EOS]',
        special_tokens=[('[BOS]', 1), ('[EOS]', 2)])
    # Loading for counting must override both serialized inference settings.
    tokenizer.enable_truncation(max_length=4)
    tokenizer.enable_padding(length=512)
    tokenizer.save(str(snapshot / 'tokenizer.json'))
    return root
