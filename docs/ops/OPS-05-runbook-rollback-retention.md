# OPS-05 Operational Runbook: Deployment, Observability, Rollback & Retention

This runbook documents production/demo operations for the self-hosted **PII Detection & Secure PDF Redaction MVP** (`api`, `postgres`, `worker`, `ml-service`, and optional HTTPS `caddy` reverse proxy).

---

## 1. Out-of-Repo Configuration & HTTPS Deployment (`OPS-02`)

Never store `.env` files, TLS private keys, or credentials inside the git working tree (`scripts/check_secrets.py` blocks commits if `.env`, `*.key`, or `*.pem` exist in the repo).

1. Create an external environment file owned by the operator running Docker Compose with restricted permissions:
   ```bash
   sudo install -d -o "$USER" -g "$USER" -m 750 /etc/pii-masking
   sudo install -o "$USER" -g "$USER" -m 600 .env.example /etc/pii-masking/prod.env
   ```
   *(If you prefer keeping `/etc/pii-masking/prod.env` owned by `root:root` `0600`, run every `docker compose --env-file /etc/pii-masking/prod.env ...` command below with `sudo`.)*
2. Set mandatory production values in `/etc/pii-masking/prod.env`:
   - `APP_ENV=production`
   - `COOKIE_SECURE=true`
   - `JWT_SECRET_KEY` (random >= 32 chars, no whitespace)
   - `POSTGRES_PASSWORD` & `DATABASE_URL` (non-default password)
   - `ML_SERVICE_TOKEN` (random >= 32 chars, no whitespace)
   - `PII_DOMAIN=<your-domain>`
   - `TRUSTED_PROXY_CIDRS=<docker-frontend-net-cidr>` (e.g. `172.16.0.0/12`)
   - `ALLOWED_ORIGINS=` (leave empty for strict same-origin behind Caddy)
3. Start the default `lightweight_cpu` stack with HTTPS termination (the one-shot `migrate` service automatically runs `alembic upgrade head` before `api` and `worker` start):
   ```bash
   docker compose --env-file /etc/pii-masking/prod.env --profile https up -d --build
   ```
4. Seed restricted demo accounts (pass explicit credentials via `DEMO_ADMIN_PASSWORD`, `DEMO_REVIEWER_PASSWORD`, and `DEMO_USER_PASSWORD`; otherwise `seed_demo_users.py` generates random passwords and does not print them unless `--show-generated` is explicitly added for stderr output):
   ```bash
   docker compose --env-file /etc/pii-masking/prod.env exec \
     -e DEMO_ADMIN_PASSWORD='<strong-admin-password>' \
     -e DEMO_REVIEWER_PASSWORD='<strong-reviewer-password>' \
     -e DEMO_USER_PASSWORD='<strong-viewer-password>' \
     api python scripts/seed_demo_users.py --apply-db
   ```
   *(By default `api` binds `127.0.0.1:8000:8000` via `API_BIND_HOST` so plain HTTP on port 8000 is never exposed publicly when Caddy terminates HTTPS.)*
5. Optional high-RAM OPF profile (`>= 16 GB RAM` hosts):
   ```bash
   docker compose --env-file /etc/pii-masking/prod.env \
     -f docker-compose.yml -f docker-compose.opf.yml \
     --profile https up -d
   ```
   *(Note: `app/ml_service/main.py` does not yet read `ML_MODEL_PROFILE`; this override currently provisions the environment variable and 12 GB RAM / 4 CPU container envelope ahead of `ML-08` model-loader wiring and does not switch models at runtime today.)*

---

## 2. Health, Readiness & Metrics Monitoring (`OPS-04`)

| Endpoint | Auth | Exposure | Purpose |
| :--- | :---: | :---: | :--- |
| `GET /health` | None | Internal / Proxy | Liveness probe (`status`, `version`, `api_version`) |
| `GET /ready` | None | Internal / Proxy | PostgreSQL connectivity, core schema tables, and Alembic head revision probe (`200` ready / `503` not_ready) |
| `GET /metrics` | Admin Session Cookie | Blocked externally by `docker/Caddyfile` (`403`) | Admin-only PII-free queue counts, active/tombstoned document counts, storage disk headroom, and alert codes |

Alert codes emitted by `GET /metrics`:
- `FAILED_JOBS_PRESENT`: One or more active (non-tombstoned) documents have a latest job in `FAILED` state. Inspect `GET /api/v1/documents/{id}/jobs` and container logs (`docker compose logs worker`).
- `QUEUE_BACKLOG_HIGH`: `QUEUED` jobs >= 25. Verify the `ml-service` healthcheck (`GET /ready`) and inspect `worker` container status and logs (`docker compose ps worker && docker compose logs worker`; note that `worker` currently declares `HEALTHCHECK NONE`).
- `STORAGE_DISK_LOW`: Free disk space under `STORAGE_ROOT` dropped below 10%. Run retention purge immediately (Section 4).

---

## 3. Version, Schema & Model Rollback Drill (`OPS-05`)

Follow this sequence to roll back a faulty release or model checkpoint:

1. **Freeze new writes / stop traffic** (stop `caddy` or `api` container):
   ```bash
   docker compose --env-file /etc/pii-masking/prod.env stop api worker
   ```
2. **Check current Alembic revision and downgrade if schema changed** (pass `--no-deps` while `postgres` is running so Compose does not re-run the `migrate` service `upgrade head` before each downgrade):
   ```bash
   docker compose --env-file /etc/pii-masking/prod.env run --rm --no-deps api alembic current
   # Only when rolling back a schema migration (or specify an explicit target revision):
   docker compose --env-file /etc/pii-masking/prod.env run --rm --no-deps api alembic downgrade -1
   ```
3. **Checkout target release tag / commit and verify/restore pinned model checkpoints:**
   ```bash
   git checkout <known-good-tag-or-sha>
   python3 scripts/hf_models.py status
   ```
   *(Note: `hf_models.py status` checks local file presence against `configs/models.json` and does not verify full file digests. When rolling back across a model weight change, force a clean re-fetch pinned to the commit revision in `configs/models.json` and verify SHA-256 checksums before restarting `ml-service`:)*
   ```bash
   python3 scripts/hf_models.py download --model all --force
   ```
4. **Rebuild and restart services:**
   ```bash
   docker compose --env-file /etc/pii-masking/prod.env --profile https up -d --build
   ```
5. **Verify post-rollback readiness:**
   - `curl -sf http://localhost:8000/health` returns `200` with expected `version`.
   - `curl -sf http://localhost:8000/ready` returns `{"status":"ready","database":"ok"}`.
   - `docker compose exec ml-service curl -sf http://localhost:8001/ready` returns `200`.

---

## 4. Document Deletion, TTL Retention & Backup Policy (`BE-11`, `OPS-05`)

### User-Initiated Deletion (`DELETE /api/v1/documents/{document_id}`)
- Acquires a `FOR UPDATE` row lock on `documents`.
- Marks active (`QUEUED`/`RUNNING`) jobs as `CANCELLED`.
- Deletes all PII-bearing child DB rows (`verification_reports`, `export_artifacts`, `review_regions`, `review_revisions`, `detected_entities`, `document_pages`) and scrubs `original_filename` to `[DELETED]`.
- Preserves only the tombstone ID (`deleted_at`) and PII-free `audit_logs`.
- Removes all on-disk quarantine, original, preview, export, and job temp files.

### Scheduled TTL Retention Purge
Run daily (cron or host systemd timer) to enforce `RETENTION_DAYS` (default `7`), sweep residual tombstoned files, and prune expired sessions:
```bash
docker compose --env-file /etc/pii-masking/prod.env exec -T api python -c "
from app.db.session import create_db_engine, create_session_factory
from app.services.retention_service import purge_expired_documents
from app.storage.local_store import LocalDocumentStore
from config.system_config import get_config

cfg = get_config()
engine = create_db_engine(cfg.database_url)
store = LocalDocumentStore(storage_root=cfg.storage_root, temp_storage_dir=cfg.temp_storage_dir)
with create_session_factory(engine)() as db:
    summary = purge_expired_documents(db, store=store, retention_days=cfg.retention_days)
    print(summary)
engine.dispose()
"
```

### Backup & Resurrected-PII Prevention Rules
- **Exclude `pii_storage` from long-lived VM/host snapshots:** Backing up raw PDFs or previews beyond `RETENTION_DAYS` violates `BE-11` deletion guarantees and risks resurrecting deleted documents.
- **Database backups (`postgres_data`):** If backups are enabled for demo continuity, encrypt at rest and set backup retention strictly `<= RETENTION_DAYS` so deleted document metadata cannot outlive the retention window.
- **Certificate volume (`caddy_data`):** Safe to back up or regenerate automatically via ACME; never copy private keys into the git repository.
