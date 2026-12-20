#!/usr/bin/env bash
# Fills the demo tables with a made-up company. It replaces the contacts and orders that are in the connector's own database.
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose exec -T app true < /dev/null
read -r -p "This deletes the contacts and orders stored in the connector. Type yes: " answer
[ "$answer" = yes ] || { echo "Nothing was changed."; exit 1; }
password=$(grep ^POSTGRES_PASSWORD= .env | cut -d= -f2)
OWNER_URL="postgresql://postgres:$password@db/connector" docker compose run --rm --no-deps -T -e OWNER_URL app python -m connector.seed < /dev/null
