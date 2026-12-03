# Processing database access

This package provides episode-scoped operations shared by pipeline jobs. SQL
statements live in `sql/` and are included in the installed package. It is an
incremental foundation: the existing pipeline still uses its current loader.

`find_episodes_needing_chunks` reads a bounded, ordered page for one run,
show and strategy. End the read transaction before doing expensive work, and advance
`after_episode_id` using the last ID returned. A later invocation starts from
zero to find work left incomplete by an interrupted run.

`chunking_strategy` reads the run strategy, and `select_transcript_segments`
checks the stored segment count and numbering before returning a transcript.

`insert_chunk_set` takes an idle psycopg2 connection, owns one transaction, and
publishes all chunks and their set together. It returns `False` when the set is
already present and raises on a database failure, leaving no partial set. It
only accepts selected episodes with non-empty transcripts. A successful save
records the creating run. The caller is responsible for generating the complete
list of chunks; the database cannot independently validate its completeness.

Additional domain operations will be added as the corresponding stages migrate.

`create_or_get_run` atomically registers selected shows, records the chunk
strategy and creates the run and its show selection. Retrying the same Airflow
run reuses the stored selection and rejects different date bounds. The model ID
is not populated yet: the existing embedding stage determines its complete
model configuration, including runtime package versions, inside its container.
`run_episodes` is populated by the later episode download stage.

`episode_run_context`, `select_existing_episodes` and `insert_episode` support
metadata download. Each new episode and its run membership are committed in one
transaction; existing episode provenance is retained. Explicit date runs include
all episodes in the selected interval. Incremental selection includes unfinished
work; until the run has a model ID it conservatively includes all existing
show episodes, because embedding completeness cannot yet be checked precisely.
The downloader fetches a complete metadata selection before committing oldest
first, so its watermark remains safe if the process is interrupted.

`find_episodes_needing_transcripts` returns bounded pages of unchecked episodes
in a run and show. `insert_transcript` atomically records a successful check and
all segments, leaving an existing non-empty transcript or successful empty check
unchanged. The transcript job validates the full response before calling it.

`register_run_model` records the transcript embedding compatibility identity for
the run. `find_episodes_needing_embeddings` treats existing registrations with
the same compatibility fields as equivalent even when they have extra runtime
metadata. The legacy rows and vectors are retained. `select_embedding_texts`
reconstructs validated chunk text, and `insert_embedding_set` commits a complete
episode's vectors and set together.

Description embeddings have a separate compatibility identity because they use
`title: {title} | text: {description}`. The description stage verifies its base
model against the run's transcript model, selects missing or stale description
vectors and locks the selected episode while checking and saving the source text
and vector. Compatible legacy model rows and unchanged vectors are reused.
