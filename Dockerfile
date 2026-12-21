# syntax=docker/dockerfile:1
# --- 1) dashboard build ------------------------------------------------------
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- 2) runtime --------------------------------------------------------------
FROM python:3.13-slim AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data BACKUP_DIR=/data/backups DATABASE_URL=sqlite:////data/recruiter.db
WORKDIR /app
COPY backend/pyproject.toml backend/pyproject.toml
COPY backend/recruiter backend/recruiter
# Editable install keeps the repo layout (/app/backend/recruiter, /app/frontend/dist) that api.py expects.
RUN pip install -e ./backend
COPY --from=web /web/dist frontend/dist
# Non-root user; /data is the only writable place (personal data lives there — mount a named volume).
RUN useradd --create-home --uid 10001 app && mkdir -p /data && chown -R app:app /data
USER app
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/ping', timeout=4).status==200 else 1)" || exit 1
# Inside the container the API must listen on 0.0.0.0; docker-compose publishes it on the host's 127.0.0.1 only.
CMD ["recruiter", "serve", "--host", "0.0.0.0", "--i-know-it-is-exposed"]
