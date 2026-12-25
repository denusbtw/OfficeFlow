# syntax=docker/dockerfile:1
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
RUN pip install --no-cache-dir uv==0.11.32
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
# Example plugin, loadable with OFFICEFLOW_EXTRA_MODULES=examples.inventory_module.plugin
COPY examples ./examples
RUN useradd --system --uid 10001 officeflow
USER officeflow
ENV PATH="/srv/.venv/bin:$PATH"
EXPOSE 8000
# Migrations run as a separate one-shot service in compose, not here.
CMD ["sh", "-c", "if [ -n \"$PROMETHEUS_MULTIPROC_DIR\" ]; then rm -rf \"$PROMETHEUS_MULTIPROC_DIR\" && mkdir -p \"$PROMETHEUS_MULTIPROC_DIR\"; fi && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --workers \"${WEB_CONCURRENCY:-1}\""]
