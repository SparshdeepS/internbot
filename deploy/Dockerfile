# Build from the repository root: docker build -f deploy/Dockerfile .
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    INTERNAGENT_DATA_DIR=/data INTERNAGENT_HOST=0.0.0.0 INTERNAGENT_FRONTEND_DIST=/app/web
WORKDIR /app
COPY pyproject.toml ./
COPY backend/ backend/
RUN pip install --no-cache-dir ".[claude,postgres]" \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 agent \
 && install -d -o agent -g agent -m 700 /data
COPY --from=web /web/dist web/
USER agent
VOLUME /data
EXPOSE 8484
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8484/api/health', timeout=4)"
ENTRYPOINT ["internagent"]
CMD ["serve"]
