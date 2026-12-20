#!/usr/bin/env bash
# The whole installation in Docker, as in the README. Use an empty machine: it creates .env and deletes the volumes at the end.
set -euo pipefail
cd "$(dirname "$0")/../.."
[ -f .env ] && { echo "Not here: there is already an .env."; exit 1; }
step() { echo "== $*"; }
check() { python tests/stack/check.py "$@"; }
trap 'code=$?; [ $code = 0 ] || docker compose logs --tail 60; docker compose down -v >/dev/null 2>&1; rm -f .env; exit $code' EXIT
step setup; bash deploy/setup.sh; sed -i 's/^DOMAIN=.*/DOMAIN=localhost/' .env
docker compose up -d --build --quiet-pull --wait app caddy
echo yes | bash deploy/demo-data.sh
docker compose exec -T app python -m connector.cli add-user dana@pellmere.example "Dana Whitlock" sales | tee out.txt
export PASSWORD=$(sed -n 's/^Password: //p' out.txt); rm out.txt
docker compose exec -T app python -m connector.cli check | tee /dev/stderr | grep -q "read-only: yes"
for _ in $(seq 30); do curl -sk https://localhost/healthz | grep -q ok && break; sleep 1; done
step "sign in, read, suggest, approve"; check all
step "the passwords are not in the logs"; ! docker compose logs app | grep -F "$PASSWORD"
step "database restarts"; docker compose restart db; sleep 3; check read
step "backup and restore"; bash deploy/backup.sh; docker compose exec -T db psql -qU postgres connector -c "delete from app.contacts"; check empty
bash deploy/restore.sh "$(ls backups/*.dump | tail -1)"; docker compose up -d --wait app; check read
step "start again from nothing but the volumes"; docker compose down; docker compose up -d --wait app caddy; check read
step "a blocked person is out at once"; docker compose exec -T app python -m connector.cli block dana@pellmere.example; check blocked
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'
echo "ALL STACK CHECKS PASSED"
