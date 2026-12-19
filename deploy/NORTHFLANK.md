# Northflank deployment

Use the repository root Dockerfile for all services and jobs. Build from main. Do not put credentials in GitHub or Docker build arguments.

## Resources
- PostgreSQL addon: private network, backups enabled. Link credentials to the variables in northflank.env.example. Set DB_SSLMODE to the actual supported TLS mode; prefer require or verified TLS.
- Redis addon: link authenticated broker URL to CELERY_BROKER_URL (use rediss:// if required).
- Web combined service: default Docker command, HTTP port 8000, public HTTPS. Set ALLOWED_HOSTS to exact public hostname (no scheme), CSRF_TRUSTED_ORIGINS to its HTTPS origin. Generate a strong SECRET_KEY and share it across services. Set PRODUCTION=1 only at runtime. Trust forwarded HTTPS headers only behind Northflank's trusted ingress; do not expose Gunicorn directly.
- Persistent volume: mount /app/media on the web service, writable by UID/GID 10001. Keep one web replica with this filesystem storage design. Back up volume and database together. Never publish the media directory as static content; use the existing authorized agreement view.
- Migration job: same image and runtime secrets, command sh deploy/migrate.sh. Run once before first deployment and before promoting subsequent schema changes. Do not run migrations in every web replica.
- Worker service: private, no public port, command sh deploy/worker.sh.
- Beat service: private, exactly one replica, command sh deploy/beat.sh. Its schedule file is ephemeral; restart can affect scheduling. Tasks must be idempotent.
- Liveness HTTP /healthz/; readiness HTTP /readyz/. Set probe Host to an allowed hostname or use a TCP probe if unavailable.

## First release
1. Run the full test suite against PostgreSQL in staging, including cash reconciliation and offline retries.
2. Build image and create addons, secrets and persistent volume.
3. Run migration job; inspect logs and stop on errors.
4. Run a one-off job with python manage.py createsuperuser (interactive shell if needed).
5. Start web and check HTTPS, login, static assets and agreement uploads.
6. Start worker and beat only after verifying rent and penalty policies and provider configuration.
7. Test backup restoration and financial acceptance before real tenant data.

## Demo vs production
Web + PostgreSQL can demonstrate interactive functionality, but without Redis/worker/beat, scheduled rent, penalties, mobile status and SMS will not run automatically. Check current Northflank resource limits before provisioning. No live deployment or provider activation is performed by this repository configuration.
