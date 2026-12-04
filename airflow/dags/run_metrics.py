"""Format database-backed pipeline progress as a compact table."""

from radiofrance.libs.database.run_metrics import ShowMetrics


def _row(label: str, scope: int | None, complete: int, processed: int,
         known: bool, estimated: bool = False) -> list[str]:
    """Build one row, distinguishing unknown totals from confirmed zero counts."""
    scope_text = 'Calculating…' if scope is None else f'{scope:,}'
    if estimated and scope is not None:
        scope_text += ' (estimated)'
    if not known:
        return [label, scope_text, 'Checking…', 'Checking…', 'Checking…']
    remaining = 'Calculating…' if scope is None else f'{max(0, scope - complete):,}'
    if estimated and scope is not None:
        remaining += ' (estimated)'
    return [label, scope_text, f'{max(0, complete - processed):,}', f'{processed:,}', remaining]


def describe_metrics(show: str, metrics: ShowMetrics, rate: float | None = None,
                     description_rate: float | None = None) -> str:
    """Show scope, existing work, run commits and remaining work for every stage.

    Transcripts count completed checks including empty results. Missing chunk sets
    use a character-based estimate until exact sets exist. No total is claimed
    before episode selection or transcript acquisition establishes its scope.
    Duration estimates remaining embedding work; explicitly identify any embedding
    stage without a measured rate instead of hiding the available partial estimate.
    """
    selected = metrics['selection_complete']
    checked = metrics['transcripts_checked']
    transcripts_ready = selected and checked == metrics['episodes']
    scope = metrics['chunks_estimate'] if transcripts_ready else None
    estimated = metrics['unchunked_transcripts'] > 0
    model_known = selected and (metrics['model_known'] or metrics['episodes'] == 0)
    rows = [
        ['Stage', 'In scope', 'Existing', 'Processed', 'Remaining'],
        _row('Episodes', metrics['episodes'] if selected else None, metrics['episodes'],
             metrics['episodes_generated'], selected),
        _row('Transcripts', metrics['episodes'] if selected else None, checked,
             metrics['transcripts_generated'], selected),
        _row('Chunks', scope, metrics['chunks'], metrics['chunks_generated'], selected, estimated),
        _row('Transcript embed.', scope, metrics['embeddings'], metrics['generated'], model_known, estimated),
        _row('Description embed.', metrics['descriptions_eligible'] if selected else None,
             metrics['description_embeddings'], metrics['descriptions_generated'], model_known),
    ]
    widths = [max(len(row[column]) for row in rows) for column in range(5)]
    table = [row[0].ljust(widths[0]) + ' | '
             + '  '.join(cell.ljust(width) for cell, width in zip(row[1:], widths[1:])).rstrip()
             for row in rows]
    separator = '-' * widths[0] + '-+-' + '--'.join('-' * width for width in widths[1:])
    lines = [f'[{show}]', table[0], separator, *table[1:]]
    if rate and rate > 0:
        lines.append(f'Transcript embedding rate: {rate:.2f}/s')
    if description_rate and description_rate > 0:
        lines.append(f'Description embedding rate: {description_rate:.2f}/s')
    duration = 'Calculating…'
    if not model_known:
        duration = 'Checking…'
    elif scope is not None:
        pending = max(0, scope - metrics['embeddings'])
        descriptions = max(0, metrics['descriptions_eligible'] - metrics['description_embeddings'])
        if pending == 0 and descriptions == 0 and not estimated:
            duration = '0s'
        else:
            seconds = 0.0
            timed = False
            untimed: list[str] = []
            for count, observed_rate, stage in ((pending, rate, 'transcripts'),
                                                 (descriptions, description_rate, 'descriptions')):
                if count > 0:
                    if observed_rate and observed_rate > 0:
                        seconds += count / observed_rate
                        timed = True
                    else:
                        untimed.append(stage)
            if timed:
                duration = f'{seconds:.0f}s' + (' (estimated)' if estimated else '')
                if untimed:
                    duration += ' + untimed ' + ', '.join(untimed)
    return '\n'.join([*lines, f'Estimated duration: {duration}'])


def run_totals(shows: dict[str, ShowMetrics]) -> ShowMetrics:
    """Sum counters; totals remain unknown until all shows have known scope."""
    keys = ('episodes', 'transcripts', 'chunks', 'embeddings', 'generated',
            'description_embeddings', 'descriptions_generated', 'descriptions_eligible',
            'episodes_generated', 'transcripts_checked', 'transcripts_generated',
            'chunks_generated', 'chunks_estimate', 'unchunked_transcripts')
    return ShowMetrics(**{key: sum(item[key] for item in shows.values()) for key in keys},  # pyright: ignore[reportArgumentType]
        model_known=bool(shows) and all(item['model_known'] for item in shows.values()),
        selection_complete=bool(shows) and all(item['selection_complete'] for item in shows.values()))
