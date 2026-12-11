"""Verify underlying child exceptions appear in the parent without dumping tracebacks."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).parent.parent / 'dags'))
from run_failures import failed_stage_messages, task_failure_reason


class RunFailureTests(unittest.TestCase):
    def test_docker_exception_wins_over_generic_exit_status(self) -> None:
        """Surface the exact oversized segment despite a later Docker wrapper error."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / 'dag_id=radiofrance_chunk/run_id=pipeline__prepare__run__chunk/task_id=chunk'
            task.mkdir(parents=True)
            reason = 'ValueError: Episode 218, segment 480: 443 tokens exceeds chunk limit 384 (prefix and special tokens included)'
            records = [{'event': reason}, {'event': 'Task failed with exception', 'error_detail': [
                {'exc_type': 'DockerContainerFailedException', 'exc_value': "Docker container failed: {'StatusCode': 1}"}]}]
            (task / 'attempt=1.log').write_text('\n'.join(json.dumps(record) for record in records))
            failures = failed_stage_messages('prepare_episodes', 'prepare__run',
                {'download': 'success', 'chunk': 'failed', 'transcript_embedding': 'upstream_failed'},
                lambda dag, run: {'chunk': 'failed'}, root)
            self.assertEqual(set(failures), {'chunk'})
            self.assertIn('FAILED: chunk', failures['chunk'])
            self.assertIn('Episode 218, segment 480: 443 tokens exceeds chunk limit 384', failures['chunk'])
            self.assertNotIn('StatusCode', failures['chunk'])
            self.assertLessEqual(max(map(len, failures['chunk'].splitlines())), 96)

    def test_latest_attempt_and_python_exception(self) -> None:
        """Use the numeric attempt number and structured Python exception details."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / 'dag_id=embed_episodes/run_id=run/task_id=description_embedding'
            task.mkdir(parents=True)
            (task / 'attempt=2.log').write_text('ValueError: old attempt')
            (task / 'attempt=10.log').write_text('invalid log record\n' + json.dumps({
                'error_detail': [{'exc_type': 'ConnectionError', 'exc_value': 'Inference server unavailable'}]}))
            self.assertEqual(task_failure_reason(root, 'embed_episodes', 'run', 'description_embedding'),
                             'ConnectionError: Inference server unavailable')

    def test_missing_logs_do_not_break_monitoring(self) -> None:
        """Identify failed tasks even when their local log files are absent."""
        with TemporaryDirectory() as directory:
            failures = failed_stage_messages('prepare_episodes', 'run', {'prepare_pipeline': 'failed'},
                lambda dag, run: {}, Path(directory))
            self.assertIn('Failure details unavailable', failures['prepare_pipeline'])
            self.assertIn('prepare_episodes', failures['prepare_pipeline'])


if __name__ == '__main__':
    unittest.main()
