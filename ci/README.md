# Code validation

[Code validation](../.github/workflows/code-validation.yml) runs on every push
and pull request, with an optional manual trigger. It has two independent jobs:

| Job | Checks |
| --- | --- |
| Analysis | Pyright, Compose configuration, shell syntax and imports of all nine maintained DAGs |
| Tests | Download/chunk/embedding job tests, database tests and Airflow tests |

Both jobs use Python 3.14 on Ubuntu 24.04. GitHub actions are pinned to release
commit SHAs, uv downloads are cached, repository permissions are read-only and
checkout credentials are not persisted. New commits cancel older in-progress
runs for the same Git ref. There are no branch or path filters.

## Dependencies and test data

`pyproject.toml` defines the stage groups; `uv.lock` pins every resolved dependency.
The workflow installs uv 0.13.9, runs `uv lock --check`, and synchronizes the test
profile into `.venv` and the MCP-test profile into `venv/mcp`. Airflow and MCP use
separate environments because their `uvicorn` pins differ. Pyright uses both paths.
See [dependency management](../docs/dependencies.md) for the full group layout.

No embedding runtime is needed by analysis or unit tests: model libraries are
loaded dynamically, and tests use deterministic vectors and temporary fixtures.
No API key, Hugging Face token or model download is required. The optional
representative-sample test is skipped because generated sample data is not
committed. Live model inference belongs to the manual integration workflow.
Hugging Face and Transformers offline modes are enabled for both validation jobs.

PostgreSQL 17 and pgvector are installed from PGDG in the test runner, following
the [pgvector GitHub Actions guidance](https://github.com/pgvector/setup-pgvector#ubuntu).
The existing database test harness starts a private cluster under `/tmp`, applies
the real initialization scripts, checks restart persistence and roles, runs the
database/Airflow suites, then stops/removes only that cluster. It does not connect
to an existing host database. `PG_BINDIR` selects the PostgreSQL 17 binaries.
The setup checks and application tests therefore use the same database major
version as Compose. No containers are started by this workflow.

Compose validation uses a CI-only UI password and the checkout path supplied by
the workflow. It does not read your `.env`, access your Docker volumes or deploy
anything. Network access is needed to install dependencies, but tests mock
Radio France calls and do not contact an embedding server.

## Run checks on a configured checkout

With uv and PostgreSQL/pgvector installed:

```bash
uv run --locked --group test pyright
uv run --locked --group test python ci/check_dags.py
bash ci/run-tests
AIRFLOW_UI_PASSWORD=ci-only-password docker compose --profile embedding config --quiet
```

Set `PG_BINDIR=/usr/lib/postgresql/17/bin` when selecting PostgreSQL 17 explicitly.
`ci/run-tests` invokes the same maintained job and database test entry points as
the GitHub workflow. Superseded Make-based loaders and their old-schema tests
have been removed; validation targets the containerized pipeline.

`ci/check_dags.py` intentionally checks the maintained DAG IDs as well as import
errors. Add a new DAG to that expected set when intentionally extending the
pipeline. A failure in either Analysis or Tests fails code validation. No commit
or push is performed by the workflow, and it requires no repository secrets.

The source and scripts have been validated locally, including the temporary
database suite. The first hosted run still needs to be observed after this
workflow is pushed; runner provisioning and cold dependency installation are
not reproduced by the local test run.

## Full pipeline integration

[Pipeline integration](../.github/workflows/pipeline-integration.yml) runs only
when manually triggered; pushes do not start it. Select a branch and choose
**Run workflow** in GitHub Actions. GitHub requires the workflow to exist on the
default branch before offering the manual button.

Configure two repository Actions secrets:

- `OPENAPIKEY`: the Radio France API key, mounted into the download container.
- `HF_TOKEN`: a Hugging Face read token whose account can download
  `google/embeddinggemma-2` (accept its access terms on Hugging Face first).

The existing AWS secrets and `AIRFLOW_FERNET_KEY` are not used. The workflow runs
entirely on a disposable Ubuntu runner; it does not connect to your installation.
It starts with an empty application database and selects exactly the two committed episode IDs
in `fixtures/le-cours-de-l-histoire.json`. Metadata and transcripts are fetched
live, with transcript segment counts checked before publication.
A missing episode or changed transcript fails the run without substitution.

It builds the download, chunking and Airflow images, downloads the pinned model,
pulls the published Triton CPU image and starts the services. A real inference
check runs from inside Airflow before unpausing the parent and child DAGs. Airflow runs the five database-backed stages
and generates the catalogue. The driver triggers a second run with the same
selection to check that committed results are reused.

`verify-integration.sql` checks both run selections, episode and transcript
counts, chunks, normalized 256-dimensional vectors, description snapshots and
that the second run created no replacement artefacts. Diagnostics and the
catalogue are uploaded; credentials and model weights are excluded.

Local database tests exercise the same SQL checks on two synthetic transcripts
with deterministic vectors. They do not replace a live GitHub integration run.

## Shared Python package

Processing code lives in `jobs/`; shared modules without a `main()` remain in
`src/radiofrance/libs/`
(`catalogue`, `types`, `transcript_json`). Download-specific selection and state
helpers live alongside the download job.
From the repository root, `uv sync --locked --group test` installs it in editable
mode for development. Stage dependencies are groups in `pyproject.toml`; `uv.lock`
pins their resolutions. Containers install a regular copy with SQL resources
from `services/database/sql`. The download stage reads the committed per-show cutoff and
uses the selected database run and commits episode results. See [dependency setup](../docs/dependencies.md).

The job entry points are `python -m download.job`, `python -m chunking.job`,
`python -m embedding.description_database_job`,
`python -m embedding.transcript_database_job` and `python -m catalogue.job`. The standalone
fetch commands are `python -m download.fetch_episodes` and
`python -m download.fetch_transcripts`. Their arguments are unchanged.

After source changes, rebuild the affected processing images and the Airflow image;
Compose no longer mounts individual processing modules into Airflow.

The full integration pipeline also exports the HTML catalogue after database
verification. CI checks the index link, the catalogue count manifest, and both
fixed episode IDs in the show page. The generated site is included in the uploaded
diagnostics under `catalogue/`.

Integration explicitly selects the fixed fixture show in the parent trigger form
and enables both per-show coordinators as well as all five stages. The driver saves
parent task timestamps and checks that every preparation completes before any
embedding coordinator starts, including on the reuse run. Fresh database
initialization includes the `shows` registry. Local database tests cover URL
validation, registration idempotence, enabled selection, transaction rollback and
acquisition/loading for a show absent from the former hard-coded list.

Airflow task logs are uploaded as `task-logs.tar.gz` so original timestamped
paths (including colons) are preserved without violating artifact filename rules.
Extract that archive to inspect individual task attempts. Other diagnostics and
the generated HTML catalogue remain directly browsable in the artifact.
