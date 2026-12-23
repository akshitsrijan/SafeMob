FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes --only-binary :all: -r requirements.lock
COPY safemob_mcp ./safemob_mcp
RUN python -m compileall -q safemob_mcp && useradd --system --uid 10001 --no-create-home safemob
USER safemob

EXPOSE 8090
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request as u; u.urlopen(f\"http://127.0.0.1:{os.environ.get('MCP_PORT', '8090')}/health\", timeout=4)"]
CMD ["python", "-m", "safemob_mcp"]
