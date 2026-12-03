FROM python:3.14-slim-trixie
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_NO_CACHE=1
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}"
COPY pyproject.toml uv.lock /app/
COPY src /app/src
COPY jobs /app/jobs
COPY services/database/sql /app/services/database/sql
RUN uv sync --locked --no-default-groups --group database --no-editable
USER 10001:10001
ENTRYPOINT ["python", "-m", "database_loader.job"]
