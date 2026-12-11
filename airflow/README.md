# RadioFrance Airflow pipeline

The current DAGs live in `airflow/dags/` and run processing containers through
DockerOperator. Follow the [Compose deployment guide](DEPLOYMENT.md) for setup,
UI access, fixed `.env` login credentials, persistence and troubleshooting.

| DAG | Purpose |
| --- | --- |
| `radiofrance_smoke` | Check scheduling and persistent output |
| `radiofrance_download` | Download episode metadata into PostgreSQL |
| `radiofrance_transcript` | Acquire and commit transcript checks |
| `radiofrance_chunk` | Commit complete chunk sets |
| `radiofrance_transcript_embedding` | Commit transcript embedding sets |
| `radiofrance_description_embedding` | Commit description vectors |
| `prepare_episodes` | Coordinate metadata, transcripts and chunking for one show |
| `embed_episodes` | Coordinate description and transcript embedding for one prepared show |
| `radiofrance_pipeline` | Select shows, run the stages and refresh the HTML catalogue |

Trigger `radiofrance_pipeline` for a complete run. The stages share a database
run ID and use PostgreSQL as their handover. A new pipeline run resumes missing
work; automatic retries are disabled. See the parent `monitor_run` task log for
committed counts and observed throughput. All selected shows finish preparation
before embeddings begin. Both phases serialize their shows; prepared shows can
still complete if another show fails, but catalogue generation requires all
selected shows to succeed. The embedding endpoint and manual server lifecycle
are unchanged.

## Layout

- `dags/`: current DAG definitions.
- `Dockerfile`, `configure`, `DEPLOYMENT.md`: image, host settings and deployment guide.
- `test/`: checks for the current processing DAGs.

Compose mounts `airflow/dags/` read-only at `/opt/airflow/dags/`.

[Code validation](../ci/README.md) checks the current implementation on pushes
and pull requests. The manually triggered pipeline integration workflow exercises
two fixed episodes through the complete containerized pipeline.

## Checks

```bash
uv run --locked --group test pyright
uv run --locked --group test python -m unittest discover -s airflow/test -p 'test_*.py'
```

See the [deployment architecture](../docs/deployment-architecture.md),
[download](../jobs/download/README.md), [chunking](../jobs/chunking/README.md),
[embedding](../jobs/embedding/README.md) and [database](../services/database/README.md) guides.

## Remote embedding service

An optional `embedding` Compose profile now runs the published Triton CPU image.
The lightweight asynchronous client is available in Airflow's dependency group;
both description and transcript embedding run as Airflow Python tasks through
Triton. Start the embedding service before a run and rebuild Airflow for the new
tasks. No embedding job image or model cache is needed in Airflow. See
[client setup and smoke test](../docs/embedding-client.md).

The parent `monitor_run` log also summarizes failed preparation and embedding
stages. It reads the original exception from child task logs in Airflow's configured
`logging.base_log_folder`, which the current deployment shares with its workers.
For an oversized segment it includes the episode ID, segment index, token count
and chunk limit. Summaries wrap to short lines and identify the child DAG/run for
further inspection; the completion XCom includes these failures. Missing local
logs are reported explicitly without failing the monitor. Remote-only task logging
would require adapting this reader. Successful monitor completion does not turn a
failed processing run into a successful one.
