# qa-agents API + web UI + aiagentgalaxy portal shell. Build from the repository root:
#   docker build -f deployment/Dockerfile -t qa-agents:0.6.2 .
FROM node:20-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json* ./
RUN npm install --no-audit --no-fund --loglevel=error
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    QA_API_ROOT=/data QA_PORTAL=1 QA_API_EXECUTION=disabled QA_UI_DIST=/app/web/dist
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 qa
WORKDIR /app
COPY . /app
COPY --from=web /web/dist /app/web/dist
RUN pip install ".[server,analyzers]" && mkdir -p /data && chown -R qa:qa /data
USER qa
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=4)"
CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]
