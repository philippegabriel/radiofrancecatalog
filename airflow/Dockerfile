FROM apache/airflow:3.3.2-python3.14
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
COPY airflow/ui_auth.py /opt/airflow-bootstrap/ui_auth.py
USER root
RUN mkdir -p /opt/radiofrance-package && chown airflow:root /opt/radiofrance-package
USER airflow
WORKDIR /opt/radiofrance-package
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_NO_CACHE=1 \
    PATH="/opt/radiofrance-package/.venv/bin:${PATH}"
COPY --chown=airflow:root pyproject.toml uv.lock ./
COPY --chown=airflow:root src ./src
COPY --chown=airflow:root jobs ./jobs
COPY --chown=airflow:root services/database/sql ./services/database/sql
# Isolate the locked application environment from the base image's user-site packages.
RUN uv sync --locked --no-default-groups --group airflow --no-editable
