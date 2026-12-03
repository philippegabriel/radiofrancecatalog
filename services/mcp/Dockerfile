FROM python:3.14-slim-trixie
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_NO_CACHE=1
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 HF_HUB_CACHE=/models RF_MCP_HOST=0.0.0.0 \
    TOKENIZERS_PARALLELISM=false HF_HUB_DISABLE_TELEMETRY=1 \
    OMP_NUM_THREADS=4 MKL_NUM_THREADS=4
WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}"
COPY pyproject.toml uv.lock /app/
COPY src /app/src
COPY jobs /app/jobs
COPY services/database/sql /app/services/database/sql
RUN uv sync --locked --no-default-groups --group mcp --no-editable
RUN useradd --uid 10001 --create-home mcp
COPY services/mcp/server.py services/mcp/retrieval.py ./services/mcp/
COPY services/mcp/sql/ ./services/mcp/sql/
USER mcp
EXPOSE 8000
CMD ["python", "services/mcp/server.py"]
