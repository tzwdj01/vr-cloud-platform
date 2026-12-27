#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
mkdir -p data storage/scenes storage/uploads

echo "[1/2] Building and starting vr-cloud-platform container..."
docker compose up -d --build

echo "[2/2] Waiting for health check..."
for i in $(seq 1 20); do
  if curl -sf http://127.0.0.1:8800/health >/dev/null 2>&1; then
    echo "Service is healthy!"
    curl -s http://127.0.0.1:8800/health
    echo ""
    exit 0
  fi
  sleep 1
done
echo "Health check did not pass within 20s; check: docker compose logs"
exit 1
