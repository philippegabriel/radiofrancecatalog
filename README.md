# Fetch metadata from Radio France podcasts

The project is organised by execution role: `airflow/` contains orchestration,
`jobs/` contains short-lived container definitions, and `services/` contains the
database and MCP services. Each job's Python code lives alongside its Dockerfile;
shared Python code remains in `src/radiofrance/`.
The catalogue currently runs in the database-loader image.

* API: [Radio France's Open API](https://developers.radiofrance.fr/doc/en)
## Retrieve all metadata from:
* https://www.radiofrance.fr/franceinter/podcasts/affaires-sensibles
* https://www.radiofrance.fr/franceculture/podcasts/lsd-la-serie-documentaire
* https://www.radiofrance.fr/franceculture/podcasts/les-nuits-de-france-culture
* https://www.radiofrance.fr/franceculture/podcasts/les-pieds-sur-terre
* https://www.radiofrance.fr/franceculture/podcasts/le-cours-de-l-histoire
* https://www.radiofrance.fr/franceculture/podcasts/mecaniques-du-journalisme
## Python dependencies and commands

The project uses [uv](https://docs.astral.sh/uv/) with `pyproject.toml`, a committed
`uv.lock`, and separate groups for Airflow, CPU embeddings and MCP. Start with
`uv sync --locked --group test`; see [dependency setup and commands](docs/dependencies.md)
for local development, command entry points, CI and containers.

## Workflow

Start the [Airflow Compose setup](airflow/DEPLOYMENT.md), then trigger
`radiofrance_pipeline` and select registered shows or provide new show URLs.
Optional date bounds select historical episodes. The pipeline runs episode
download → transcript acquisition → chunking → transcript embeddings →
description embeddings, committing completed results to PostgreSQL at each
stage. It then refreshes the static HTML catalogue in `data/catalogue/`.

The parent run's `monitor_run` log displays selected shows and committed counts.
After a failure, start a new pipeline run; completed episode results are reused.
See [pipeline storage and recovery](docs/storage.md) and the [database guide](services/database/README.md).

[Code validation](ci/README.md) runs on pushes and pull requests. The manually
triggered pipeline integration workflow tests a fixed ten-episode sample and a
second run that verifies committed results are reused.
