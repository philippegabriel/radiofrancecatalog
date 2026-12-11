"""Download episode metadata, acquire transcripts and commit complete chunk sets."""

from collections.abc import Mapping

from airflow.sdk import DAG, task
from show_stages import PipelineRuns, prepare_stage_runs, show_params, stage_operator


with DAG(
    dag_id='prepare_episodes',
    description='Internal per-show coordinator: Download episode metadata, acquire transcripts and commit complete chunk sets.',
    doc_md="""
## Purpose and flow
Download episode metadata, acquire transcripts and commit complete chunk sets.
The parent radiofrance_pipeline queues shows serially within this phase and waits
for every show's preparation to finish before starting any embedding coordinator.
All stage inputs, scope and completed artefacts are read/written in PostgreSQL;
only run IDs and show parameters pass between coordinators.

## Configuration and recovery
Trigger radiofrance_pipeline with shows and optional date bounds. The parent
supplies the frozen database_run_id, show and URL. Enable both per-show
coordinators and the five stage DAGs. Configure the database, Docker stage images
and existing Triton endpoint. The embedding server is started/stopped manually;
this refactor adds no server lifecycle management or backend selector.
Automatic retries and child resets remain disabled. Start a new parent run after
failure to reuse compatible committed results. Other successfully prepared shows
can still complete embeddings; any show failure prevents catalogue generation.

## Outputs
Completed episode artefacts are committed by the existing stage DAGs. The parent
refreshes the HTML catalogue once, only after all selected shows succeed.
""",
    schedule=None, catchup=False, max_active_runs=1, default_args={'retries': 0},
    params=show_params(), tags=['radiofrance', 'internal'],
) as dag:
    @task(multiple_outputs=False)
    def prepare_pipeline(run_id: str, params: Mapping[str, str | None]) -> PipelineRuns:
        """Validate show/date inputs and return stage IDs for this coordinator.

        Inputs are the coordinator run ID and show parameters; the result is a
        small XCom mapping of child identities. A missing show URL is resolved
        with a read-only database lookup. No artefacts or files are written.
        """
        return prepare_stage_runs(run_id, params)

    references = prepare_pipeline()  # pyright: ignore[reportCallIssue]
    download = stage_operator('download', {'show': '{{ params.show }}'})
    transcript = stage_operator('transcript', {'show': '{{ params.show }}'})
    chunk = stage_operator('chunk', {'show': '{{ params.show }}'})
    _ = references >> download >> transcript >> chunk
