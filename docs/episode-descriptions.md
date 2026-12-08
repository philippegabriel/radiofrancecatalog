# Episode-description embeddings

The `radiofrance_description_embedding` Airflow DAG reads selected episodes
from PostgreSQL and commits each description embedding directly to the database.
It sends formatted text through the Triton client in the Airflow container;
no model is loaded in Airflow. It encodes the episode title and nonblank description using the configured model,
256 dimensions and the `title: {title} | text: {description}` document template.
See [pipeline storage](storage.md) for the current workflow.

The following measurements record a completed historical backfill. The one-off
backfill tool used at the time has since been removed.

## First measured sample

On 2026-11-02 the local sample processed 50 episodes across all six shows (9, 9,
8, 8, 8, 8), using batch size 4 and four CPU threads. Description text totalled
10,394 characters. Encoding took 8.42 seconds; model loading took 13.29 seconds;
total job time was 21.79 seconds. Linux peak process RSS was 2,398 MiB. The 50
NPY files occupy 57,600 bytes, excluding JSON metadata.

A retry encoded zero new episodes and reused all 50 checkpoints. The first database
load wrote 50 rows; a second load changed zero rows. The generated local evidence
was removed during data cleanup; the figures above describe that historical run.

Three query smoke tests checked retrieval on the small sample; this was not a judged retrieval-quality benchmark or a comparison against the whole transcript corpus.

## Completed g4dn description backfill

The 2026-11-02 backfill selected all 22,291 nonblank episode descriptions. One
London g4dn.xlarge Spot worker reused the 50 sample vectors and encoded 22,241 new
vectors using CUDA FP32, batch size 32 and four CPU threads. Inference took
336.34 seconds; the embedding job took 396.20 seconds including model loading
and local file work (excluding instance provisioning, dependency installation
and model download). This is not a g4dn versus g6 benchmark; no g6 was launched.

The worker uploaded immutable per-episode NPY checkpoints concurrently. Inputs,
model configuration and completion metadata are retained with the results:

```text
s3://9c47ab5c-5039-42c1-a790-7e732bde98f4/data/embedding-output/embeddinggemma2-fp32-256/episode-descriptions-20261102/
```

Their NPY payload files occupied 25,679,232 bytes. The PostgreSQL loader inserted
22,241 new vectors and left the 50 existing sample vectors unchanged. Verification
found zero missing eligible descriptions and zero stale snapshots; transcript
corpus counts were unchanged. The temporary local backfill output and reports were
removed during data cleanup. The S3 location above records the historical upload.
