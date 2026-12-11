"""Import the completed segment audit atomically, without changing transcript content."""

import argparse
import json
import itertools
from io import StringIO
import time
from pathlib import Path
from typing import cast

from audit_segment_tokens import SegmentAudit
from audit_token_lengths import SQL, connect_database


def main() -> None:
    """Bulk-load a completed audit into its model-qualified table and verify its summary.

    Refuse existing counts for this model, a different model identity, incomplete
    files, unknown segments, or mismatched totals. Any failure rolls back all
    inserts. The report and count file are retained for verification and recovery.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    report = cast(SegmentAudit, json.loads(args.report.read_text()))
    database = connect_database()
    try:
        with database, database.cursor() as cursor:
            cursor.execute((SQL / 'select_audit_model.sql').read_text(), (json.dumps(report['model']),))
            identity = cursor.fetchone()
            if identity is None or identity[0] != report['database_model_id']:
                raise ValueError('Audit model identity does not match the database')
            cursor.execute((SQL / 'verify_segment_token_counts.sql').read_text(), (identity[0],))
            if cursor.fetchone()[0]:
                raise ValueError('Counts already exist for this model; refusing to overwrite them')
            copy_sql = (SQL / 'copy_segment_token_counts.sql').read_text()
            loaded = 0
            next_report = time.monotonic() + 15
            with Path(report['segment_counts_file']).open() as counts:
                # Bound each COPY statement's foreign-key trigger queue while
                # keeping the complete import in one transaction.
                for batch in itertools.batched(counts, 65536):
                    cursor.copy_expert(copy_sql, StringIO(''.join(batch)))
                    loaded += len(batch)
                    now = time.monotonic()
                    if now >= next_report:
                        print(f'Staged {loaded:,} / {report["rows_scanned"]:,} segment counts; '
                              'transaction not yet committed.', flush=True)
                        next_report = now + 15
            cursor.execute((SQL / 'verify_segment_token_counts.sql').read_text(), (identity[0],))
            count, maximum, over_limit = cursor.fetchone()
            if (count != report['rows_scanned'] or maximum != report['maximum_formatted_tokens']
                    or over_limit != report['exceeding_limits']['384']):  # JSON object keys are strings.
                raise ValueError('Imported counts do not match the completed audit; rolling back')
            print(f'Verified {count:,} database segment counts for model {identity[0]}; '
                  f'maximum {maximum} tokens; {over_limit:,} exceed 384.', flush=True)
    finally:
        database.close()


if __name__ == '__main__':
    main()
