# Radio France pipeline

Airflow coordinates the local processing containers while PostgreSQL holds
pipeline scope, completed artefacts and search data. Docker Compose runs Airflow
and PostgreSQL with separate Airflow metadata and Radio France application
databases on the same PostgreSQL server.

```text
Airflow → episode download → transcript download → chunking
        → transcript embeddings → description embeddings → HTML catalogue
                       ↕
                   PostgreSQL
```

Each stage receives the database run ID and selected show. Metadata, complete
transcripts, chunk sets and embedding sets are committed at the stage that
produces them. Chunking strategies and embedding compatibility identities allow
multiple configurations. Airflow assets are not needed to represent each episode.

If a task fails, the user starts a new parent run. Database selections make
completed work reusable and incomplete episodes eligible for processing. The
current local embedding containers load SentenceTransformers on CPU. A later
embedding service can use the same episode-level recovery boundary.

See the [deployment guide](../airflow/DEPLOYMENT.md),
[storage and recovery](storage.md), and [integration checks](../ci/README.md).
