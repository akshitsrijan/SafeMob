# Build context is the repository root, after services/backend, services/maps and contracts are merged.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_NO_CACHE=1
RUN pip install --no-cache-dir "uv>=0.9,<1"
# The backend validates requests against contracts/ and finds it by this folder layout.
WORKDIR /app
COPY contracts ./contracts
# Validation results for /v1/model/performance.
COPY models/thresholds.json ./models/thresholds.json
COPY services/maps ./services/maps
COPY services/backend ./services/backend
WORKDIR /app/services/backend
RUN uv sync --frozen --no-dev --python /usr/local/bin/python && useradd --system --uid 10001 --no-create-home safemob
ENV PATH="/app/services/backend/.venv/bin:$PATH"
USER safemob

EXPOSE 8000
# There is no health endpoint without a token, so this only checks that the port answers.
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 8000), 4).close()"]
CMD ["uvicorn", "safemob_backend.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
