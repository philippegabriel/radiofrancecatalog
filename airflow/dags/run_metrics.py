"""Format database-backed pipeline progress for the Airflow log."""

from radiofrance.libs.database.run_metrics import ShowMetrics


def describe_metrics(show: str, metrics: ShowMetrics, rate: float | None = None) -> str:
    """Format committed counts and optional observed embedding commit throughput."""
    text = (f"[{show}] episodes={metrics['episodes']}, transcripts={metrics['transcripts']}, "
            f"chunks={metrics['chunks']}, embeddings={metrics['embeddings']} "
            f"({metrics['generated']} generated this run), description embeddings="
            f"{metrics['description_embeddings']}/{metrics['descriptions_eligible']}")
    if rate is not None and rate > 0:
        text += f'; observed embedding commit throughput {rate:.2f}/s'
        remaining = max(0, metrics['chunks'] - metrics['embeddings'])
        text += f'; estimated remaining {remaining / rate:.0f}s at this rate'
    return text


def run_totals(shows: dict[str, ShowMetrics]) -> ShowMetrics:
    """Sum committed counts across the selected shows."""
    keys = ('episodes', 'transcripts', 'chunks', 'embeddings', 'generated',
            'description_embeddings', 'descriptions_generated', 'descriptions_eligible')
    return ShowMetrics(**{key: sum(item[key] for item in shows.values()) for key in keys})  # pyright: ignore[reportArgumentType]
