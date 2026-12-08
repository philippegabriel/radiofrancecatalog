# Radio France pipeline

Airflow coordinates processing while PostgreSQL holds run scope, completed
artefacts and search data. Docker Compose runs Airflow and PostgreSQL, with
separate Airflow metadata and Radio France application databases on one server.

```text
Airflow → episode download → transcript download → chunking
        → description embeddings → transcript embeddings → HTML catalogue
                     |                    |
                     +-- Triton gRPC -----+
                         local CPU or remote GPU service
All stages read and commit completed results in PostgreSQL.
```

Download, transcript acquisition and chunking run in transient job containers.
Both embedding stages run as Python tasks in the Airflow container and send
bounded asynchronous inference requests to a separate Triton server. Catalogue
generation also runs inside Airflow. No model weights or PyTorch are needed in
Airflow. The MCP query encoder retains its existing separate local runtime.

Each stage receives the database run ID and selected show. Metadata, transcripts,
chunk sets and embeddings are committed by the stage that produces them.
Chunk strategies and embedding compatibility identities support multiple
configurations; the model identity is frozen when the database run is created.
The inference server must advertise that same model/revision, precision, vector
size, normalization and token limit before inference is accepted.

Compose optionally starts the published Triton CPU image using its `embedding`
profile. `RF_EMBEDDING_ENDPOINT` can instead point to a separately deployed server
on another machine. The endpoint and concurrency are deployment/runtime settings,
not vector identity. The pipeline does not manage server lifecycles or retry
inference automatically. The operator keeps the server available for the run.

After failure, start a new parent run. Completed compatible work is reused.
Description vectors are committed individually; transcript vectors are committed
as a complete episode set. An interrupted episode is regenerated without partial
filesystem caching. Unified monitoring measures committed results, while child
embedding logs describe inference submission and response timing.

See [deployment](../airflow/DEPLOYMENT.md),
[local and remote embedding service setup](embedding-client.md),
[storage and recovery](storage.md), and [integration checks](../ci/README.md).
