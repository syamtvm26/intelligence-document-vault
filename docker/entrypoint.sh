#!/bin/sh
set -e
case "$1" in
  api)
    exec uvicorn app.main:get_app --factory --host 0.0.0.0 --port 8000 \
      --proxy-headers --forwarded-allow-ips="${DV_FORWARDED_ALLOW_IPS:-127.0.0.1}" ;;
  worker)
    exec arq app.workers.worker.WorkerSettings ;;
  migrate)
    exec alembic upgrade head ;;
  *)
    exec "$@" ;;
esac
