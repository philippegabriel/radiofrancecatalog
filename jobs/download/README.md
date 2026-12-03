# Episode download migration

The Airflow download DAG now calls `python -m download.episodes` with a database
run ID and show. It commits metadata and run membership to PostgreSQL, one
transaction per episode. It reads the API secret from a runtime-mounted file and
the database connection from standard libpq environment variables. The full
pipeline remains in transition until transcript and later stages are migrated.

To recover from failure, start a new pipeline run. Episode metadata is fetched
before publication and committed oldest first, so a restart can safely use the
committed watermark, including episodes sharing its second. Explicit date runs
include all existing episodes within their bounds. When the run has no model ID,
incremental runs conservatively select all existing episodes of the show as
well; later stages determine which work is needed.

## Previous file-based download job

The instructions below describe `download.job`, retained temporarily while the
remaining stages are migrated. They do not describe the current Airflow DAG.

For the current directory layout and upgrade commands, see [pipeline storage](../../docs/storage.md).

# Download stage

The download job uses PostgreSQL as the catalogue source of truth. It reuses
`download.fetch_episodes.fetch_all` and
`download.fetch_transcripts.fetch_transcript` for acquisition. No baseline CSV,
cumulative catalogue CSV, temporary catalogue table or CSV merge is involved.
The standalone episode CLI can still export CSV when explicitly requested.

## Cutoff and publication contract

Inputs are a supported show, the application database connection (standard
`PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD` variables), an API key
and a new output directory. Initialize the application database before running.
The API key comes from `RADIOFRANCE_API_KEY` or an explicit runtime-mounted
`--api-key-file`; the file takes precedence. Secrets are never written into artifacts.

One read-only SQL statement reads `MAX(published_ts)`, the show's committed
row count and episode IDs at that timestamp. The connection closes before API
requests begin. An empty show uses cutoff zero and downloads from the beginning;
a database error fails the job and never causes an implicit full download.
The API request includes the cutoff second, then skips the already-committed
IDs at that boundary. New episodes sharing that second are retained.

Only the final database-loading stage commits new episodes. Failed acquisition,
chunking, embedding or an uncommitted load leaves the cutoff unchanged, so a
new pipeline run retries from the database's committed state. Successfully
committed episodes are skipped on the next run. This is incremental acquisition
by publication timestamp, not reconciliation of backdated episodes or older
missing transcripts. Per-show execution remains serialized by the pipeline DAG.

Outputs:

```text
data/episodes/EPISODE_ID.json   # shared episode metadata, including description
data/runs/<UTC timestamp>/<show>/download/
  manifest.json                # version 2; DB cutoff/count and shared artifact paths
data/transcripts/EPISODE_ID.json # accumulated raw transcripts
```

Each shared episode JSON is a single-element array with the existing catalogue fields. `published_ts`
is an integer; the other fields are strings. The metadata IDs must match the
manifest's transcript IDs exactly. Chunk CSVs and embedding NPY files belong to
later stages and keep their existing formats.

Corpus files are published individually and the run metadata is published atomically.
Shared transcripts may survive failures for reuse by a later run. Missing transcripts or changed fixed-sample counts fail
the job; failed staging directories are removed. Existing completed directories
are never overwritten. Completed directories use mode 0755 and files 0644 so
Airflow's separate container user can verify them. No database writes, S3 calls
or Airflow asset events occur in this job.

## Running through Airflow

Follow [Airflow deployment](../../airflow/DEPLOYMENT.md). The download child runs on
`RF_DOCKER_NETWORK` and connects to the application database using
`RF_DATABASE_HOST`, `RF_DATABASE_PORT` and the privately supplied
`RF_DATABASE_PASSWORD`. The API-key file is mounted read-only from `.OpenAPIKey`.
The Airflow container no longer needs a baseline mount.

After upgrading an existing checkout, rebuild the affected images and recreate
Airflow without deleting the database volume:

```bash
sudo docker build -f jobs/download/Dockerfile -t radiofrance-download:dev .
sudo docker build -f jobs/chunking/Dockerfile -t radiofrance-chunk:dev .
sudo docker build -f jobs/embedding/Dockerfile -t radiofrance-embedding:dev .
sudo docker compose build airflow database-loader
sudo docker compose up -d --wait --wait-timeout 300 airflow
```

Download manifests are now version 2. New download runs must be used with the
updated chunk and database images; old CSV-based download runs are not supported.
Embedding/chunk output formats and the application schema are unchanged.
No database migration, re-embedding or volume reset is required.

## Running directly

Set the libpq connection variables for the existing application database, keeping
the password out of command arguments. For host execution the default Compose
address is 127.0.0.1:55432. For a container use the Compose network and hostname
`postgres:5432`.

```bash
export PGHOST=127.0.0.1 PGPORT=55432 PGUSER=radiofrance PGDATABASE=radiofrance
read -rsp 'Database password: ' PGPASSWORD; export PGPASSWORD
uv run --locked --group test python -m download.job \
  --show mecaniques-du-journalisme \
  --api-key-file .OpenAPIKey \
  --data-root data \
  --output-dir data/runs/2026-11-03_14-30-00-000000Z/affaires-sensibles/download
```

The default delay between transcript requests is one second. Use
`--transcript-delay` to change it. `PGPASSWORD` is consumed by libpq; the command
has no database-credential argument to appear in the process list.

## Fixed integration sample

`--episode-selection PATH` selects the committed episode IDs and transcript
segment counts from a fixture. It requires the selected show to be empty in the
application database. Metadata still comes from the live API; unavailable IDs or
changed segment counts fail the run without replacement. GitHub integration uses
its fresh disposable database and no catalogue CSV files.

## Validation

```bash
uv run --locked --group test pyright
bash ci/run-tests
```

Offline tests cover database failure, empty state, same-timestamp IDs, retries,
JSON validation, atomic publication, container permissions, the full artifact
chain, database cutoff advancement on commit and a subsequent no-op download.
Live API and real-model validation use the manual pipeline-integration workflow.

## Transcript stage

The separate `radiofrance_transcript` DAG invokes `python -m download.transcripts`
in the same download image. It receives the database run ID and show, reads the
selected episodes in bounded pages, and commits each complete check and its
segments together. A 404 or a successful empty response becomes an empty
transcript with `checked_run_id`; other HTTP errors and malformed data fail the
stage without marking that episode checked. Completed checks are retained when
the user starts a new pipeline run. Empty successful checks are not automatically
rechecked; a separate recheck mechanism can be added later.
