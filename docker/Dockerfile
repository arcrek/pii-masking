# ==============================================================================
# Multi-stage, Multi-target Dockerfile for PII Detection & Secure Redaction MVP
# Targets: api, worker, ml-service
# Reproducible build with security hardening (non-root user, minimal layers)
# ==============================================================================

# Stage 1: Frontend static bundle builder
FROM node:22-alpine AS frontend-builder

WORKDIR /frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

# Stage 2: Python dependency builder (API & worker stack; zero ML packages)
FROM python:3.11-slim AS python-builder

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /install

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir --prefix=/install/prefix -r requirements.txt

# Stage 3: Shared minimal Python runtime base
FROM python:3.11-slim AS python-base

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    APP_PORT=8000 \
    PATH="/usr/local/bin:${PATH}"

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Create dedicated non-root user (appuser:appgroup, uid/gid 10001)
RUN groupadd -g 10001 appgroup && \
    useradd -u 10001 -g appgroup -s /bin/bash -m appuser

WORKDIR /app

# Copy compiled Python environment from python-builder
COPY --from=python-builder /install/prefix /usr/local

# Setup persistent directory structure with restricted permissions
RUN mkdir -p /app/storage/private /app/storage/temp /app/logs /app/checkpoints && \
    chown -R appuser:appgroup /app && \
    chmod -R 750 /app/storage

# Copy ONLY runtime application directories
COPY --chown=appuser:appgroup app/ /app/app/
COPY --chown=appuser:appgroup config/ /app/config/
COPY --chown=appuser:appgroup configs/ /app/configs/
COPY --chown=appuser:appgroup engine/ /app/engine/
COPY --chown=appuser:appgroup scripts/ /app/scripts/
COPY --chown=appuser:appgroup checkpoints/ /app/checkpoints/
COPY --chown=appuser:appgroup alembic.ini /app/alembic.ini
COPY --chown=appuser:appgroup alembic/ /app/alembic/

# Target 1: API Server (serves backend API + compiled frontend assets)
FROM python-base AS api

COPY --from=frontend-builder --chown=appuser:appgroup /frontend/dist /app/frontend/dist

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# Target 2: Background Worker (OCR + PDF redaction system binaries)
FROM python-base AS worker

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-vie \
    tesseract-ocr-eng \
    poppler-utils \
    qpdf \
    libgl1 \
    libglib2.0-0 \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

USER appuser

HEALTHCHECK NONE

CMD ["python", "-m", "app.worker.runner"]

# Target 3: Internal ML Serving Layer
FROM python-base AS ml-service

# Bake all ML/NLP dependencies (spacy, pyvi, huggingface-hub, Presidio, en_core_web_lg)
# into ml-service only so api/worker remain slim and ML-free with zero runtime egress.
COPY requirements-ml.txt /tmp/requirements-ml.txt
RUN pip install --no-cache-dir -r /tmp/requirements-ml.txt && \
    rm -f /tmp/requirements-ml.txt

USER appuser

EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -f http://localhost:8001/ready || exit 1

CMD ["uvicorn", "app.ml_service.main:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "1"]
