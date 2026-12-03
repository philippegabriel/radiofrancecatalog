FROM python:3.14-slim-trixie
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_NO_CACHE=1
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 \
    HF_HUB_DISABLE_TELEMETRY=1 HOME=/home/embedding \
    HF_HOME=/home/embedding/.cache/huggingface \
    HF_HUB_CACHE=/home/embedding/.cache/huggingface/hub \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}"
COPY pyproject.toml uv.lock /app/
COPY src /app/src
COPY jobs /app/jobs
COPY services/database/sql /app/services/database/sql
RUN uv sync --locked --no-default-groups --group embedding --group database --no-editable
USER 10001:10001
ENTRYPOINT ["python", "-m", "embedding.transcript_embedding"]
