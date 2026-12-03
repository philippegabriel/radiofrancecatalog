# Processing runs and provenance

`runs` records a run's start time, optional inclusive start and end dates,
optional chunk strategy and embedding model, and an optional Airflow run ID.
`run_shows` and `run_episodes` record the actual show and episode selections.
Both use composite primary keys to prevent duplicate membership.
Because `run_shows` references show IDs, the older show-ID rollback scripts
cannot remove those IDs while run tracking is installed. Do not use that legacy
rollback on this schema without first designing how to preserve run selections.

`episodes`, `chunk_set`, `embedding_set` and `episode_embedding` have a
`created_run_id` foreign key. `transcript.checked_run_id` identifies the most
recent successful check. An empty transcript may be checked again; a non-empty
transcript is considered immutable. The check time is approximated by the run's
`started_at`. In particular, it is not the precise completion time of an
individual request.

The migration creates one synthetic run with `run_kind='baseline'` and start time
1 November 2026 00:00 UTC. Existing episodes and artefacts are attributed to that
run, and missing transcript rows are inserted as empty. This is an assumed
baseline, not evidence that those episodes were checked on that date or that one
real run created them. Historical `run_shows` and `run_episodes` are intentionally
left empty because their selections are unknown. On a fresh database, the same
baseline run is created without selecting any data.

Apply the migration to an existing volume:

```bash
docker compose exec -T postgres psql -U airflow -d airflow -v ON_ERROR_STOP=1 < services/database/init/50-processing-runs.sql
```

The transaction aborts if an existing `transcript.checked_at` contains values
other than the agreed baseline. Otherwise it replaces that column with the
run reference. Reapplying the migration does not relabel newer records that
have no provenance. A fresh volume applies the same SQL during initialization.

The provenance columns remain nullable while the pipeline is being migrated.
The parent now records processing runs and the migrated stages populate their run IDs. Until stages are migrated, newly created
rows can therefore lack run IDs. The new tables alone do not provide restart
semantics, create the run selection, or enforce complete sets; those changes
belong to the subsequent pipeline work. In particular the existing loader does
not yet replace an empty transcript if a later check finds a nonempty one.

Run `bash services/database/test/test-processing-runs` to test fresh setup,
legacy migration and reapplication against a disposable Docker database.
