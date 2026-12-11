"""Summarize failed child tasks from the shared local Airflow task logs."""

from collections.abc import Callable, Mapping
import json
from pathlib import Path
import re
import textwrap
from typing import NotRequired, TypedDict, cast

from show_stages import run_reference, Stage


class ErrorDetail(TypedDict):
    exc_type: str
    exc_value: str


class LogEvent(TypedDict):
    event: NotRequired[str]
    error_detail: NotRequired[list[ErrorDetail]]


type ReadStates = Callable[[str, str], Mapping[str, str | None]]


def task_failure_reason(log_root: Path, dag_id: str, run_id: str, task_id: str) -> str:
    """Read a bounded tail of the latest local attempt, preferring the container's exception.

    Reads only beneath Airflow's configured log directory. JSON task errors cover
    Python tasks; traceback exception lines cover Docker stdout. Missing, malformed
    or unavailable local logs produce an explicit fallback and never stop monitoring.
    """
    unavailable = 'Failure details unavailable in local logs; open the failed task log.'
    directory = log_root / f'dag_id={dag_id}' / f'run_id={run_id}' / f'task_id={task_id}'
    if not directory.resolve().is_relative_to(log_root.resolve()):
        return unavailable
    try:
        attempts = [path for path in directory.glob('attempt=*.log')
                    if path.stem.removeprefix('attempt=').isdigit()]
        if not attempts:
            return unavailable
        latest = max(attempts, key=lambda path: int(path.stem.removeprefix('attempt=')))
        with latest.open('rb') as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 262144))
            lines = stream.read().decode('utf-8', errors='replace').splitlines()
    except OSError:
        return unavailable
    exception = ''
    detail = ''
    for line in lines:
        try:
            value: object = json.loads(line)
        except (ValueError, TypeError):
            value = {'event': line}
        if not isinstance(value, dict):
            continue
        record = cast(LogEvent, value)
        event = record.get('event', '')
        if isinstance(event, str) and re.match(r'^[\w.]+(?:Error|Exception):\s', event.strip()):
            exception = event.strip()
        errors = record.get('error_detail', [])
        if isinstance(errors, list):
            for error in errors:
                if isinstance(error, dict) and isinstance(error.get('exc_type'), str) and isinstance(error.get('exc_value'), str):
                    detail = f"{error['exc_type']}: {error['exc_value']}"
    return exception or detail or unavailable


def failed_stage_messages(coordinator_dag: str, coordinator_run: str,
                          states: Mapping[str, str | None], read_states: ReadStates,
                          log_root: Path) -> dict[str, str]:
    """Return concise root failures for a show's coordinator and its failed stage DAGs.

    Reads task states through the SDK and shared task logs; writes nothing. Failed
    stage triggers are resolved to their child tasks instead of just reporting the
    generic TriggerDagRunOperator exception. Upstream failures are consequences,
    not additional root errors. Lines wrap to keep the parent monitor readable.
    """
    result: dict[str, str] = {}
    stages = {'download', 'transcript', 'chunk', 'description_embedding', 'transcript_embedding'}
    for stage, state in states.items():
        if state != 'failed':
            continue
        dag_id, child_run = coordinator_dag, coordinator_run
        failed_tasks = [stage]
        if stage in stages:
            dag_id = f'radiofrance_{stage}'
            child_run = run_reference(coordinator_run, cast(Stage, stage))
            failed_tasks = [task for task, status in read_states(dag_id, child_run).items() if status == 'failed']
        reasons = [f'{task}: {task_failure_reason(log_root, dag_id, child_run, task)}' for task in failed_tasks]
        if not reasons:
            reasons = ['Child stage failed; open its task logs for details.']
        lines = [f'  FAILED: {stage}']
        for reason in reasons:
            lines.extend(textwrap.wrap(reason, width=96, initial_indent='    ', subsequent_indent='    '))
        lines.extend(['    Airflow child:', f'      {dag_id}'])
        lines.extend(textwrap.wrap(f'Run: {child_run}', width=96, initial_indent='      ', subsequent_indent='      '))
        result[stage] = '\n'.join(lines)
    return result
