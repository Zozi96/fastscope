#!/usr/bin/env bash
# Smoke test: boot the showcase API on a real uvicorn server and hit
# it over real HTTP (auth flow, CRUD, Swagger surface).
# Usage: bash examples/smoke.sh [port]
set -euo pipefail
PORT="${1:-8077}"
BASE="http://127.0.0.1:${PORT}"
cd "$(dirname "$0")/.."
PY=".venv/bin/python"
[ -x "$PY" ] || PY="python3"

"$PY" -m uvicorn examples.showcase_api:app --port "$PORT" \
  --log-level warning &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true' EXIT
for i in $(seq 1 50); do
  curl -sf "$BASE/health" >/dev/null && break || sleep 0.2
done

echo "== health =="
curl -sf "$BASE/health"
echo
echo "== docs pages =="
curl -sf -o /dev/null -w "docs %{http_code}\n" "$BASE/docs"
curl -sf -o /dev/null -w "oauth2-redirect %{http_code}\n" \
  "$BASE/docs/oauth2-redirect"
echo "== login (Swagger password flow) =="
TOKEN=$(curl -sf -X POST "$BASE/auth/token" \
  -d "username=zozi&password=secret&grant_type=password&scope=read%20write" \
  | "$PY" -c "import sys, json; print(json.load(sys.stdin)['access_token'])")
echo "token issued: ${TOKEN:0:12}..."
echo "== create + list items =="
curl -sf -X POST "$BASE/items" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"smoke-widget","price":3.5}'
echo
curl -sf "$BASE/items" -H "Authorization: Bearer $TOKEN"
echo
echo "== unauthenticated is 401 =="
CODE=$(curl -s -o /dev/null -w "%{http_code}" "$BASE/items")
[ "$CODE" = "401" ] && echo "401 ok" || { echo "expected 401, got $CODE"; exit 1; }
echo "SMOKE OK"
