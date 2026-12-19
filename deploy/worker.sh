#!/bin/sh
set -eu
exec celery -A config worker --loglevel=INFO --concurrency="${CELERY_CONCURRENCY:-2}"
