"""Shared validation and stage triggers for per-show preparation and embedding."""

from collections.abc import Mapping
import re
from typing import Literal, TypedDict

from radiofrance.libs.radiofrance.date_range import date_range
from radiofrance.libs.radiofrance.shows import show_url as validate_show_url
from radiofrance.libs.database.shows import read_show_choices, resolve_shows, registry_dsn

from airflow.sdk import Param
from airflow.sdk.definitions.param import ParamsDict
from airflow.providers.standard.operators.trigger_dagrun import TriggerDagRunOperator


type Stage = Literal['download', 'transcript', 'chunk', 'transcript_embedding', 'description_embedding']


class PipelineRuns(TypedDict):
    download: str
    transcript: str
    chunk: str
    transcript_embedding: str
    description_embedding: str


class StageConf(TypedDict):
    show: str


def run_reference(parent_run_id: str, stage: Stage) -> str:
    """Create a distinct Airflow child run ID for one processing stage."""
    return f'pipeline__{parent_run_id}__{stage}'


def stage_operator(stage: Stage, configuration: StageConf | None = None) -> TriggerDagRunOperator:
    """Trigger an existing stage and defer until success; propagate child failure to the pipeline.

    Input is a stage name, the database run ID and selected show. The operator
    creates an Airflow DAG run, without copying files or creating asset events.
    Waiting uses the triggerer rather than occupying a processing worker slot.
    """
    stage_conf = dict(configuration or {})
    stage_conf['database_run_id'] = "{{ params.get('database_run_id') or '' }}"
    return TriggerDagRunOperator(
        task_id=stage, trigger_dag_id=f'radiofrance_{stage}',
        trigger_run_id=f"{{{{ ti.xcom_pull(task_ids='prepare_pipeline')['{stage}'] }}}}",
        conf=stage_conf, wait_for_completion=True, deferrable=True,
        fail_when_dag_is_paused=True, reset_dag_run=False, skip_when_already_exists=False,
        allowed_states=['success'], failed_states=['failed'], poke_interval=15,
        doc_md=f'Trigger radiofrance_{stage} with this pipeline run’s explicit child identity, database run ID and show. Wait without holding a worker slot. Continue only after child success; fail if the stage fails or is paused. Existing child runs are never reset automatically.',
    )


def prepare_stage_runs(run_id: str, params: Mapping[str, str | None]) -> PipelineRuns:
    """Validate show/date options and return distinct stage IDs without producing artefacts.

    Inputs are the coordinator Airflow run ID and show parameters. Resolve a
    registered URL with a read-only database query only when the URL is omitted.
    Return child identities; run scope and all artefacts remain in PostgreSQL.
    """
    date_range(params.get('from_date'), params.get('to_date'))
    show = params.get('show') or ''
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', show):
        raise ValueError('Invalid show slug')
    url = params.get('show_url')
    if not url:
        url = resolve_shows({'shows': [show], 'all_enabled': False, 'new_show_url': []}, registry_dsn())[0]['url']
    if validate_show_url(url)['slug'] != show:
        raise ValueError('Show URL does not match show')
    return {'description_embedding': run_reference(run_id, 'description_embedding'),
        'download': run_reference(run_id, 'download'), 'transcript': run_reference(run_id, 'transcript'),
        'chunk': run_reference(run_id, 'chunk'), 'transcript_embedding': run_reference(run_id, 'transcript_embedding')}


def show_params() -> ParamsDict:
    """Return independent trigger parameters shared by both per-show coordinators."""
    return ParamsDict({
        'from_date': Param(None, type=['null', 'string'], format='date', description='Inclusive Paris broadcast date; optional historical selection.'),
        'to_date': Param(None, type=['null', 'string'], format='date', description='Inclusive Paris broadcast date; optional historical selection.'),
        'database_run_id': Param(None, type=['null', 'integer'], description='Application processing run ID supplied by the parent.'),
        'show': Param('', type='string', examples=read_show_choices(), title='Show'),
        'show_url': Param(None, type=['null', 'string'], title='Show URL', description='Optional override; leave blank to use the registered show URL.')})
