FROM python:3.12-slim-bookworm AS builder
LABEL org.opencontainers.image.source https://github.com/JU-SoftwareEng4AI-DAES-Group2-2026/Validation_Service_C1
COPY --from=ghcr.io/astral-sh/uv:0.12.7 /uv /uvx /bin/
ENV UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1
WORKDIR /app

# Cache dependencies separately from application changes. Never re-resolve the lock.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY src/ ./src/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM builder AS test
ENV PATH="/app/.venv/bin:$PATH"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --dev --no-editable
COPY test/ ./test/
COPY tools/ ./tools/
CMD ["/app/.venv/bin/python", "-m", "pytest", "test", "-q", "-p", "no:cacheprovider"]

FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --create-home app
COPY --from=builder /app/.venv /app/.venv
COPY tools/docker_smoke_test.py ./tools/docker_smoke_test.py
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import json, urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2); assert r.status == 200 and json.load(r)['status'] == 'ok'"]
# Bring the database schema up to date (Alembic), then serve. A failed migration
# stops the container instead of serving with a wrong schema.
CMD ["sh", "-c", "python -m validation_service_c1.db.migrate && exec uvicorn validation_service_c1.api:app --host 0.0.0.0 --port 8000"]

# Optional replay tool; the API image does not need the dataset.
FROM runtime AS replay
COPY tools/ ./tools/


ENTRYPOINT ["python", "tools/chunk_sender.py"]
CMD ["--url", "http://validation-service:8000/v1/chunks"]

# Keep the API as the default target for docker build and the existing registry pipeline.
FROM runtime AS service
