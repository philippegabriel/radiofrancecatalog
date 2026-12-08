# Pipeline storage and recovery

PostgreSQL is the source of truth for pipeline state and produced podcast data.
A pipeline run records its date bounds and model/strategy in `runs`, selected
shows in `run_shows`, and selected episodes in `run_episodes`. The stages use
that run ID to find their work. Existing legacy files under `data/` are not
inputs to the current pipeline.

The application stores episode metadata and complete transcripts, chunk sets,
transcript embedding sets and description embeddings in PostgreSQL. Each
transcript or episode-scoped derived set is committed atomically. Existing model
registrations with compatible vector identities are reused, even if their old
runtime metadata differs. `created_run_id` identifies a creator; a transcript's
`checked_run_id` identifies its last successful check.

The parent generates HTML under `data/catalogue/` after all shows succeed.
The PostgreSQL Docker volume persists the database; follow the
[database guide](../services/database/README.md) for connection details and backups.

## Select shows or register new ones

Trigger `radiofrance_pipeline` and choose registered shows, all enabled shows,
or provide new Radio France show URLs. The parent records the resolved show
selection in the application database before running each show in sequence.

## DAG hierarchy

```text
radiofrance_pipeline
  select_shows
  process_shows → process_episodes (one per show)
    radiofrance_download → radiofrance_transcript → radiofrance_chunk
    → radiofrance_description_embedding → radiofrance_transcript_embedding
  catalogue
  monitor_run
```

## Unified pipeline progress

Open `monitor_run` → Logs on the parent run. It identifies the configured Triton
endpoint and request scheduling, then reports selected shows and
committed episode, transcript, chunk, transcript-vector and description-vector
counts. It estimates observed embedding commit throughput from successive
samples. This rate includes processing and database time; it is not an
inference-only benchmark. A long episode has no committed vectors until its
complete set is saved.

## Limit a run to broadcast dates

Optional inclusive `from_date` and `to_date` refer to calendar days in
Europe/Paris. They constrain episode selection for each chosen show. Without
bounds, the download stage uses the committed per-show publication watermark;
existing episodes needing transcript checks or compatible embeddings are also
selected. Model identity is frozen before download; compatibility checks include
legacy model registrations and description source text. The API cutoff does not reconcile new backdated
episodes automatically.

## Recovery

Automatic task retries are disabled. On failure, inspect the child task log and
start a new parent run. Committed results are reused; an interrupted episode is
processed again. A successful empty transcript check is retained and is not
rechecked automatically. A future explicit recheck can address transcripts
published later by Radio France.

The one-off migration/backfill tools and older file-based commands remain
available separately. Their files are not part of normal pipeline handover.
