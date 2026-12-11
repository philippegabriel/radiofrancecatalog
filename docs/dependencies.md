# Dependencies and commands with uv

Python dependencies live in `pyproject.toml`; `uv.lock` records their exact resolved
versions. The current target is CPython 3.14 on Linux x86-64, matching the laptop,
GitHub runner and container images. `.python-version` selects Python 3.14.
The CLI and container builds use uv 0.13.9.

## Local setup and checks

With uv installed, run from the project root:

```bash
uv sync --locked --group test
UV_PROJECT_ENVIRONMENT=venv/mcp uv sync --locked --no-default-groups --group mcp-test
uv run --locked --group test pyright
uv run --locked --group test python ci/check_dags.py
bash ci/run-tests
```

The main environment is `.venv/`. The separate MCP environment is `venv/mcp/`;
Pyright includes its site-packages as an additional search path. The test wrapper
selects and synchronizes the appropriate locked environment automatically. The
PostgreSQL tests still need installed PostgreSQL/pgvector binaries and create only
a disposable cluster under `/tmp`. Set `PG_BINDIR` to choose the server version.
`RF_MCP_TEST_ENVIRONMENT` can select a different MCP test environment.

Existing `venv/airflow`, `venv/radiofrance` and other environments are not deleted
by this migration. `AGENTS.md` and the check scripts now use the uv-managed
checker in `.venv`.
No database migration, model download or corpus conversion is involved.

## Dependency groups

| Group | Purpose |
| --- | --- |
| `dev` | Pyright; installed by default |
| `database` | PostgreSQL loading and catalogue export |
| `download` | Database access and Radio France HTTP acquisition |
| `chunking` | Database access and standalone token counting, without model inference libraries |
| `airflow` | Airflow, required providers and their constrained dependency closure |
| `test` | Airflow, download and chunking dependencies for deterministic pipeline tests |
| `model-download` | Hugging Face CLI, without PyTorch or model inference libraries |
| `embedding-client` | Asynchronous Triton gRPC client and NumPy, without inference libraries |
| `embedding` | SentenceTransformers and CPU-only PyTorch |
| `mcp-test` | MCP SDK/server and database libraries, without the embedding runtime |
| `mcp` | Complete MCP runtime, including the embedding group |

Airflow's official Python 3.14 constraints pin `uvicorn==0.52.4`; the MCP server
uses `uvicorn==0.54.0`. uv's declared group conflicts preserve their separate
environments. Do not combine `airflow`/`test` with `mcp`/`mcp-test`/`embedding`.
Airflow's pins are scoped to its group instead of constraining the MCP/model
runtime globally. They cover its actual dependency closure rather than installing
all optional Airflow providers.

Use a separate environment for local query encoding (MCP and the query helper):

```bash
UV_PROJECT_ENVIRONMENT=venv/radiofrance \
  uv run --locked --no-default-groups --group embedding python query_to_embedding.py --help
```

For native MCP use the full group, rather than the model-free test group:

```bash
UV_PROJECT_ENVIRONMENT=venv/mcp \
  uv run --locked --no-default-groups --group mcp python services/mcp/server.py
```

Select the group on each `uv run` invocation. In particular, `.venv` is normally
used for Airflow/testing; use the explicit separate environment above for model
or MCP runtime work. Do not run `uv sync --all-groups`: these environments are
intentionally incompatible.

## Project commands

The entry points call the Python `main()` functions in the stage packages under
`jobs/`; the module names below can also be used with `python -m`.

| Command | Module | Group |
| --- | --- | --- |
| `rf-fetch-episodes` | `download.fetch_episodes` | `download` |
| `rf-fetch-transcripts` | `download.fetch_transcripts` | `download` |
| `rf-chunk-transcript` | `chunking.chunk_json_to_csv` | none |
| `rf-download` | `download.job` | `download` |
| `rf-chunk` | `chunking.job` | none |
| `rf-embed-transcripts` | `embedding.transcript_database_job` | `airflow` |
| `rf-embed-descriptions` | `embedding.description_database_job` | `airflow` |
| `rf-catalogue` | `catalogue.job` | `database` |

For example:

```bash
uv run --locked --group download rf-download --help
uv run --locked --group database rf-catalogue --help
uv run --locked --no-default-groups rf-chunk --help
```

Airflow continues to orchestrate the pipeline, and Compose manages services. uv
provides environments and executes commands; it does not replace either of them.

## Updating dependencies

Use `uv add --group GROUP PACKAGE` or edit the declarations, then `uv lock` and
run the checks above. To upgrade an existing package deliberately, use
`uv lock --upgrade-package PACKAGE`. Commit `pyproject.toml`, `.python-version`
and `uv.lock` together. CI checks that the lockfile matches the declarations and
uses `--locked`, so installations cannot silently change the resolution.

When upgrading Airflow, update its version, provider pins and dependency-closure
pins against the matching official constraints file before regenerating the
lockfile. The current source is:
https://raw.githubusercontent.com/apache/airflow/constraints-3.3.2/constraints-3.14.txt

CPU builds of `torch` and `torchvision` are explicitly sourced from the official
PyTorch CPU index. They are retained only for local query encoding and MCP; the
pipeline calls the separately deployed Triton service. The old batch embedding
Dockerfile, manifest/NPY jobs and compatibility requirements export are removed.
The query encoder lives in `radiofrance.libs.embedding_model.encoder` and keeps
its existing model, formatting and normalization behaviour.

## Containers and CI

Each CPU image copies the pinned uv binary, `pyproject.toml` and `uv.lock`, then
uses `uv sync --locked --no-default-groups --group GROUP --no-editable`. The chunk
image uses the `chunking` group for PostgreSQL and the standalone tokenizer. The
image's Python command uses the resulting virtual environment directly; uv is not required to synchronize anything at task startup.
Pipeline inference uses the configured Triton endpoint; no model is loaded in
Airflow or the transient stage containers.

Airflow retains its official base image, user and entrypoint, with the locked
application environment isolated under `/opt/radiofrance-package/.venv`.
The MCP image gets the full MCP/embedding runtime. These remain separate images;
no PyTorch packages are installed into Airflow or the download/database images.

GitHub Actions uses the pinned setup-uv action and caches uv downloads keyed by
`uv.lock`. Analysis/test environments follow the same split as local development.
The integration runner uses only `model-download` to obtain the model; actual
inference runs in the published Triton service. Live integration is still manually
triggered and uses the existing fixed episode selection.

Rebuild the affected images before using these changes in Compose. Existing
running services do not need to be changed merely to try the local uv commands.

## Remote embedding client

The Airflow group includes the lightweight `embedding-client` group. It adds the
Triton gRPC client, not PyTorch or SentenceTransformers. See
[client setup and published CPU service](embedding-client.md) for a standalone
smoke test. Both description and transcript embedding use this client inside Airflow.
Inference runs in the separately deployed published Triton service.

Airflow also installs the standalone `tokenizers` library. It reads the pinned
local tokenizer to bound oversized singleton embedding requests; no model weights
are loaded in Airflow. Compose mounts the Hugging Face cache read-only.
