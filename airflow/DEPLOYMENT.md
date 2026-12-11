For the current artifact layout and upgrade rebuild commands, see [pipeline storage](../docs/storage.md).

# Airflow with Docker Compose

This setup runs Airflow and PostgreSQL with separate Airflow metadata and
Radio France application databases in one PostgreSQL container. See the
[database guide](../services/database/README.md) for initialization and migrations.

## What runs

```text
Browser: http://localhost:8082
             |
Airflow container: API + scheduler + DAG processor + triggerer
             |
PostgreSQL 17 + pgvector container: airflow database + radiofrance database
```

The Airflow version matches the `airflow` group in `pyproject.toml`: 3.3.2 with Python 3.14.
We use its documented `standalone` command for development. It initializes
the metadata schema and generates a login automatically, so there is no separate
migration service or manual database setup. `LocalExecutor` runs tasks as processes
inside the Airflow container. A small custom image adds the pinned Docker provider;
`DockerOperator` launches download work as a separate sibling container.

## 1. Check Docker Compose

From the repository root:

```bash
docker compose version
```

This requires the Compose plugin (`docker compose`, with a space). If Docker says
`unknown command: compose`, install the plugin for your Docker installation using
the [Docker Compose installation instructions](https://docs.docker.com/compose/install/).
It is a separate component from Docker Engine. No pip installation is needed.
For this machine's Ubuntu-packaged Docker, the matching package is available:

```bash
sudo apt install docker-compose-v2
docker compose version
```

Use `sudo docker compose` instead of `docker compose` below if your account needs
sudo to access Docker. No Radio France API key needs to be exported or preserved
through sudo for this step.

## 2. Start the two services

The embedding model settings are in
[`src/radiofrance/config/embedding.json`](../src/radiofrance/config/embedding.json).
Optionally set `RF_EMBEDDING_CONFIG` in `.env` to another absolute host file path.
Set `RF_CHUNK_MAX_TOKENS` to change the default 512-token chunk ceiling, including
the document prefix and special tokens. New runs record this setting and the
pinned tokenizer as a new strategy; existing chunks are retained under their
original strategy and reused with their compatible vectors. The new ceiling
applies only to episodes without chunks, not to completed episodes. The chunk container reads the tokenizer from the host
`RF_HF_HUB_CACHE` through a read-only mount. See
[token-bounded chunking](../jobs/chunking/README.md) for failure and rebuild details.
Compose mounts it read-only into Airflow; each new pipeline run records its
model selection in PostgreSQL before processing begins. File changes affect
new runs, while retries keep their original model. See the
[embedding guide](../jobs/embedding/README.md#model-configuration-and-run-identity)
for supported settings and upgrade rebuild commands.

Prepare the writable catalogue mount as your regular user. Its group must match
`RF_GID` in `.env` (normally your primary group):

```bash
mkdir -p data/catalogue
chgrp "$(id -g)" data/catalogue
chmod g+rws data/catalogue
```

Then start the services:

```bash
docker compose config --quiet
docker compose up -d --build --wait --wait-timeout 300
docker compose ps
```

The first start downloads the images and initializes PostgreSQL and Airflow, so
allow a few minutes. Both services should become healthy. If not, inspect:

```bash
docker compose logs --tail=100 postgres airflow
```

The UI is at [localhost:8082](http://localhost:8082). Port 8082 is intentional so
the older host Airflow service on 8080 can remain running. The port binds only to
loopback. PostgreSQL publishes port 55432 on loopback by default, avoiding host
PostgreSQL on port 5432. Choose another UI port if necessary:

```bash
AIRFLOW_PORT=8083 docker compose up -d
# With sudo: sudo env AIRFLOW_PORT=8083 docker compose up -d
```

## 3. Sign in and run the smoke test

The UI login comes from the Git-ignored `.env`:

```dotenv
AIRFLOW_UI_USERNAME=admin
AIRFLOW_UI_PASSWORD=airflow-ui-dev
```

Edit these values to change the login, then recreate the service:

```bash
sudo docker compose up -d --build --wait --wait-timeout 300 airflow
```

The startup wrapper writes `/opt/airflow/ui-passwords.json` with permissions 0600
before starting Airflow. SimpleAuthManager reads this explicitly configured file;
passwords are no longer generated on volume recreation. Intentional `.env` edits
are applied on the next container recreation. Do not use `restart` to apply new
Compose environment settings. No database or volume reset is required.
These UI settings are separate from PostgreSQL credentials. The development
login is not committed through `.env`; fresh configuration supplies the defaults
above. Set a different password in `.env` as needed.

In the UI, find **radiofrance_smoke**, enable it and trigger one run.
Open `write_greeting` and inspect its logs. When it succeeds, inspect its output:

```bash
docker compose exec airflow cat /opt/airflow/smoke-output/hello.json
```

Current DAGs are loaded from `airflow/dags/`. The retired S3 DAGs and their
GitHub workflows have been removed. There are no API
requests or asset registrations in the smoke test. The separate download DAG
performs real Radio France API requests only when manually triggered.

## 4. Check persistence and stop

`restart` restarts an existing container; it does not recreate containers removed
by `down`, or start the PostgreSQL dependency when only Airflow is selected. Use
`up` first to ensure the complete stack exists and is healthy:

```bash
docker compose up -d --wait --wait-timeout 300
docker compose restart airflow
docker compose up -d --wait --wait-timeout 300
# Check the greeting and the previous run in the UI after services are healthy.
docker compose exec airflow cat /opt/airflow/smoke-output/hello.json
docker compose down
```

If `docker compose ps` shows only headings, inspect stopped containers using
`docker compose ps -a`. Bring the stack back with `docker compose up -d --wait
--wait-timeout 300`; if startup fails, inspect `docker compose logs --tail=100
postgres airflow`. Continue to use `sudo` consistently if required by your Docker
installation. None of these commands restart the Docker Engine itself.

`down` removes containers and the Compose network but keeps both named volumes:

| Volume | Contents |
|---|---|
| `radiofrance-db-volume` | Airflow and provisioned RadioFrance databases |
| `radiofrance-airflow-volume` | Airflow configuration, UI login file, logs and smoke output |

The next `docker compose up -d --wait --wait-timeout 300` reuses them. Do not add
`--volumes` to `down` unless deliberately resetting this installation:
that would delete the history, login and generated files. No host catalogue or
transcript directories are modified by the smoke test.

## 5. Build the pipeline images

From the project root, after configuring `.env` and the API key as described
in [download setup](../jobs/download/README.md), build the images:

```bash
docker build -f jobs/download/Dockerfile -t radiofrance-download:dev .
docker build -f jobs/chunking/Dockerfile -t radiofrance-chunk:dev .
docker compose build airflow
mkdir -p data/catalogue
chgrp "$(id -g)" data/catalogue
chmod g+rws data/catalogue
docker compose up -d --wait --wait-timeout 300
```

The catalogue directory must be owned by or assigned to the group recorded as
`RF_GID` in `.env`. Airflow joins that group and writes only to the dedicated
catalogue mount; the wider data mount remains read-only. If `RF_GID` differs
from your current group, use that configured group in the `chgrp` command.
The setgid bit keeps newly generated directories in the shared group.

Prefix Docker commands with `sudo` if needed. Both embedding stages now run
inside Airflow and use a separately running Triton service; no embedding job
image or Airflow model-cache mount is required. For the local CPU service:

```bash
mkdir -p "${HOME}/.cache/huggingface/hub"
docker compose --profile embedding pull embeddingserver
docker compose --profile embedding up -d --no-build --wait --wait-timeout 1800 embeddingserver
docker compose exec -T airflow python -m radiofrance.libs.embedding_client.check
```

If `.env` sets `RF_HF_HUB_CACHE`, create that directory instead. It must be writable
by `RF_UID:RF_GID`; the server reuses or downloads its model at startup. See
[embedding service setup](../docs/embedding-client.md) for token handling and how
to use a remote P50/EC2 server instead. Set `RF_EMBEDDING_ENDPOINT` in `.env`, then
recreate Airflow to apply environment changes. Stop the optional local service
explicitly after processing to release memory. The pipeline does not manage it.
The catalogue task needs its dedicated writable mount.

Existing application databases must have the
[processing-run migration](../services/database/PROCESSING_RUNS.md) applied.
Do not reset a populated volume merely to upgrade the code.

## Run the complete pipeline

In the Airflow UI enable `radiofrance_pipeline`, `prepare_episodes`, `embed_episodes`,
`radiofrance_download`, `radiofrance_transcript`, `radiofrance_chunk`,
`radiofrance_transcript_embedding` and `radiofrance_description_embedding`.
Trigger `radiofrance_pipeline` and select shows, all enabled shows, or new
Radio France show URLs. Optional inclusive date bounds select historical episodes.

The preparation phase runs episode download, transcript acquisition and chunking
for every selected show, serially. After every preparation finishes, the embedding
phase processes successful shows serially, with descriptions before transcripts.
Both phases share the same database run scope and configured Triton endpoint.
The embedding server is still started and stopped manually.

When upgrading, let active runs finish and enable the two new coordinators;
`process_episodes` is retired. No application database migration is required.
Completed results and run scope are written to PostgreSQL. The parent refreshes `data/catalogue/index.html` after all shows
succeed. Open `monitor_run` → Logs for selected shows, committed counts and
observed embedding commit throughput. The log also identifies the Triton
endpoint and request scheduling. Child embedding logs report inference submission
and completion; the parent table changes only as results commit to PostgreSQL.

If a stage fails, inspect its child task log and trigger a **new** parent run.
Completed episode results are reused and incomplete work is retried. Automatic
retries and resetting existing child runs are disabled. Empty transcript checks
are retained; an explicit recheck mechanism is not yet implemented.

```bash
uv run --locked --group test pyright
bash ci/run-tests
```

The manually triggered GitHub integration workflow verifies two live episodes
and a second run that reuses their results.
