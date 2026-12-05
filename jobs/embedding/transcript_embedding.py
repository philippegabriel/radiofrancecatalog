"""Generate immutable, normalized 256D EmbeddingGemma 2 artifacts from a chunk run."""

import argparse
import csv
import importlib
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from embedding.progress import EmbeddingReporter
from radiofrance.libs.radiofrance.embedding_config import EmbeddingIdentity
from typing import Protocol, TypedDict, cast, NotRequired
from radiofrance.libs.artifacts.storage import ensure_directory, artifact_root, publish, shared_metadata, EMBEDDING_DIRECTORY, MODEL_REVISION, run_reference

import numpy as np

from chunking.job import ChunkManifest, contained_file, verify_output as verify_chunks

MODEL_ID = 'google/embeddinggemma-2'
DIMENSIONS = 256
DOCUMENT_PREFIX = 'title: none | text: '
QUERY_PREFIX = 'task: search result | query: '
MAX_TOKENS = 8192


class FileArtifact(TypedDict):
    path: str


class Configuration(TypedDict):
    model_id: str
    revision: str
    runtime: str
    precision: str
    dimensions: int
    normalized: bool
    document_prefix: str
    query_prefix: str
    max_tokens: int
    batch_size: int
    threads: int
    packages: dict[str, str]


class EmbeddingRow(TypedDict):
    episode_id: str
    chunk_index: int
    embedding: list[float]


class EmbeddingArtifact(FileArtifact):
    episode_id: str
    chunk_count: int


class EmbeddingManifest(TypedDict):
    artifact_root: NotRequired[str]
    version: int
    stage: str
    show: str
    source_run: str
    configuration: Configuration
    episode_count: int
    chunk_count: int
    embeddings: list[EmbeddingArtifact]


class Encoder(Protocol):
    """Minimal interface used to test publication independently of model downloads."""

    def encode(self, texts: list[str]) -> list[list[float]]: ...


def write_json(path: Path, value: object) -> None:
    """Write UTF-8 metadata without accepting nonfinite JSON values."""
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def readable_tree(root: Path) -> None:
    """Publish artifacts readable by the distinct Airflow UID, even under umask 077."""
    for path in root.rglob('*'):
        path.chmod(0o755 if path.is_dir() else 0o644)
    root.chmod(0o755)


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


def validate_input(path: Path) -> ChunkManifest:
    """Validate only the chunk artifacts listed by the supplied completion manifest."""
    source = verify_chunks(path.parent)
    if path.name != 'manifest.json':
        raise ValueError('Expected a chunk-run manifest.json')
    for item in source['chunks']:
        if not re.fullmatch(r'[A-Za-z0-9_-]+', item['episode_id']):
            raise ValueError('Invalid episode ID')
    return source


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


def read_vectors(path: Path, episode: str, count: int) -> list[EmbeddingRow]:
    """Read an FP32 NPY matrix; filename identifies the episode and row i is chunk i.

    Pickled objects are forbidden. Shape, dtype and unit norms are checked before
    vectors reach the database loader. Text embedding formats are not supported.
    """
    if path.name != episode + '.npy':
        raise ValueError('Embedding identity mismatch')
    matrix = np.load(path, allow_pickle=False)
    if not isinstance(matrix, np.ndarray):
        matrix.close()
        raise ValueError('Expected an NPY matrix')
    if matrix.dtype != np.dtype('float32') or matrix.shape != (count, DIMENSIONS):
        raise ValueError('Expected float32 embedding matrix with shape (chunk_count, 256)')
    rows: list[EmbeddingRow] = [{'episode_id': episode, 'chunk_index': index,
                               'embedding': vector.tolist()} for index, vector in enumerate(matrix)]
    for row in rows:
        validate_vector(row['embedding'])
    return rows


def verify_output(directory: Path, source_manifest: Path | None = None) -> EmbeddingManifest:
    """Verify output identities, 256D norms, counts and optional source lineage."""
    manifest = cast(EmbeddingManifest, json.loads((directory / 'manifest.json').read_text()))
    raw_config = cast(dict[str, object], manifest['configuration'])
    config = cast(Configuration, {key: raw_config[key] for key in Configuration.__annotations__})
    manifest['configuration'] = config
    if manifest['version'] != 3 or manifest['stage'] != 'embedding':
        raise ValueError('Expected a version-3 NPY embedding manifest')
    if (config['model_id'], config['revision'], config['runtime'], config['precision'], config['dimensions'], config['normalized'],
        config['document_prefix'], config['query_prefix'], config['max_tokens']) != (
        MODEL_ID, MODEL_REVISION, 'sentence-transformers', 'float32', DIMENSIONS, True,
        DOCUMENT_PREFIX, QUERY_PREFIX, MAX_TOKENS):
        raise ValueError('Unexpected embedding configuration')
    seen: set[str] = set()
    paths: set[str] = set()
    total = 0
    for item in manifest['embeddings']:
        episode = item['episode_id']
        if not re.fullmatch(r'[A-Za-z0-9_-]+', episode) or episode in seen or item['path'] in paths:
            raise ValueError('Invalid or duplicate embedding episode or path')
        seen.add(episode)
        paths.add(item['path'])
        path = contained_file(artifact_root(directory), item['path'])
        count = len(read_vectors(path, episode, item['chunk_count']))
        total += count
    if manifest['episode_count'] != len(seen) or manifest['chunk_count'] != total:
        raise ValueError('Embedding manifest totals mismatch')
    if source_manifest is not None:
        source = validate_input(source_manifest)
        expected = {item['episode_id']: item['chunk_count'] for item in source['chunks']}
        actual = {item['episode_id']: item['chunk_count'] for item in manifest['embeddings']}
        if (manifest['source_run'] != run_reference(source_manifest.parent)
                or manifest['show'] != source['show'] or expected != actual):
            raise ValueError('Embedding output does not match its chunk source')
    return manifest


def run_embedding(source_manifest: Path, output: Path, model_cache: Path, batch_size: int = 1,
                  threads: int = 4, encoder: Encoder | None = None, data_root: Path | None = None) -> EmbeddingManifest:
    """Embed a completed chunk run and atomically publish immutable per-episode FP32 NPY matrices.

    Input/model mounts may be read-only. Load once per job, then reuse across all
    episodes. Empty runs publish without importing ML libraries. No database or
    network access occurs. With data_root, validated existing matrices are reused and
    only the stage manifest is run-specific. Failures remove staging, while already
    published corpus files remain reusable. Existing completion outputs are rejected.
    A run-scoped progress.json (a sibling sidecar for self-contained runs) exposes model loading, cached
    counts, inference-only rate and ETA after ten vectors and then each hundred.
    Completed metrics persist there; incomplete phases are not success markers.
    The optional encoder is an offline-test seam, never a CLI substitution.
    """
    if data_root is not None:
        data_root = data_root.resolve()
        output = output.resolve()
        source_manifest = source_manifest.resolve()
    if output.exists() and (data_root is None or (output / 'manifest.json').exists()):
        raise FileExistsError(f'Use a fresh output directory: {output}')
    if batch_size < 1 or threads < 1:
        raise ValueError('Batch size and threads must be positive')
    source = validate_input(source_manifest)
    verify_model(model_cache)
    config: Configuration = {'model_id': MODEL_ID, 'revision': MODEL_REVISION,
        'runtime': 'sentence-transformers', 'precision': 'float32', 'dimensions': DIMENSIONS,
        'normalized': True, 'document_prefix': DOCUMENT_PREFIX, 'query_prefix': QUERY_PREFIX,
        'max_tokens': MAX_TOKENS, 'batch_size': batch_size, 'threads': threads,
        'packages': {name: version(name) for name in ('torch', 'transformers', 'sentence-transformers')} if encoder is None and source['chunk_count'] else {}}
    ensure_directory(output.parent)
    cached_count = sum(item['chunk_count'] for item in source['chunks']
        if data_root is not None and (data_root / EMBEDDING_DIRECTORY / f"{item['episode_id']}.npy").is_file())
    progress = EmbeddingReporter(output, source['chunk_count'], cached_count, shared=data_root is not None)
    with tempfile.TemporaryDirectory(prefix='.embedding-job-', dir=output.parent) as temporary:
        staging = Path(temporary)
        artifacts: list[EmbeddingArtifact] = []
        for item in source['chunks']:
            path = contained_file(artifact_root(source_manifest.parent), item['path'])
            with path.open(encoding='utf-8', newline='') as stream:
                rows = list(csv.reader(stream))
            target = staging / f"{item['episode_id']}.npy"
            cached = data_root / EMBEDDING_DIRECTORY / target.name if data_root else None
            if data_root is not None and cached and cached.is_file():
                read_vectors(cached, item['episode_id'], len(rows))
                artifacts.append({'episode_id': item['episode_id'],
                    'path': str(cached.relative_to(data_root)), 'chunk_count': len(rows)})
                continue
            if rows and encoder is None:
                progress.publish('loading_model')
                encoder = SentenceEncoder(cached_snapshot(model_cache), batch_size, threads)
                progress.publish('encoding')
            matrix = np.empty((len(rows), DIMENSIONS), dtype=np.float32)
            for offset in range(0, len(rows), batch_size):
                if encoder is None:
                    raise RuntimeError('Missing encoder for nonempty source')
                batch = rows[offset:offset+batch_size]
                started = time.monotonic()
                vectors = encoder.encode([row[-1] for row in batch])
                encoding_seconds = time.monotonic() - started
                if len(vectors) != len(batch):
                    raise ValueError('Model returned the wrong number of vectors')
                for index, vector in enumerate(vectors, start=offset):
                    validate_vector(vector)
                    matrix[index] = vector
                progress.encoded(len(batch), encoding_seconds)
            np.save(target, matrix, allow_pickle=False)
            read_vectors(target, item['episode_id'], len(rows))
            published_path = target.name
            if data_root is not None and cached is not None:
                publish(target, cached)
                target.unlink()
                published_path = str(cached.relative_to(data_root))
            artifacts.append({'episode_id': item['episode_id'], 'path': published_path,
                'chunk_count': len(rows)})
            print(f"Embedded {len(rows)} chunks: {item['episode_id']}", flush=True)
        manifest: EmbeddingManifest = {'version': 3, 'stage': 'embedding', 'show': source['show'],
            'source_run': run_reference(source_manifest.parent),
            'configuration': config, 'episode_count': len(artifacts),
            'chunk_count': sum(item['chunk_count'] for item in artifacts), 'embeddings': artifacts}
        if data_root is not None:
            manifest['artifact_root'] = str(shared_metadata(manifest, output, data_root)['artifact_root'])
        write_json(staging / 'manifest.json', manifest)
        verify_output(staging, source_manifest)
        readable_tree(staging)
        if data_root is not None:
            ensure_directory(output)
            (staging / 'manifest.json').replace(output / 'manifest.json')
        else:
            staging.rename(output)
    verify_output(output, source_manifest)
    progress.publish('completed')
    return manifest


def main() -> None:
    """Embed one chunk run offline using the pinned revision in the standard HF cache."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-cache', type=Path, default=default_model_cache(), help='Hub cache root (default: HF_HUB_CACHE or ~/.cache/huggingface/hub)')
    parser.add_argument('--chunk-manifest', type=Path, required=True)
    parser.add_argument('--data-root', type=Path)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--batch-size', type=int, default=1)
    parser.add_argument('--threads', type=int, default=4)
    args = parser.parse_args()
    result = run_embedding(args.chunk_manifest, args.output_dir, args.model_cache, args.batch_size, args.threads, data_root=args.data_root)
    print(f"Published {result['chunk_count']} normalized 256D embeddings: {args.output_dir}/manifest.json")


if __name__ == '__main__':
    main()
