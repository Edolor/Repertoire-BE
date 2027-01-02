#!/usr/bin/env bash
# Runs on the server every two minutes from repertoire-deploy.timer. Starts
# the newest commit on the "live" branch, which the workflow moves only after
# the tests pass and the images are built. If the new version does not come
# up, the previous one is put back.
set -uo pipefail

ROOT=${ROOT:-/opt/repertoire}
REPO=${REPO:-$ROOT/repo}
STATE=${STATE:-$ROOT/state}
CADDY=${CADDY:-app-caddy-1}
export SETTINGS_FILE=$STATE/app.env GATEWAY_FILE=$STATE/gateway.env

exec 9>"$STATE/lock"
flock -n 9 || exit 0
cd "$REPO" || exit 1

git fetch --quiet origin live || exit 1
new=$(git rev-parse FETCH_HEAD)
current=$(cat "$STATE/current" 2>/dev/null || true)
[ "$new" = "$current" ] && [ "${1:-}" != --force ] && exit 0
[ "$new" = "$(cat "$STATE/failed" 2>/dev/null || true)" ] && [ "${1:-}" != --force ] && exit 0

compose() { docker compose -f "$REPO/deploy/droplet/compose.yml" "$@"; }

apply() {
  export IMAGE_TAG=$1 DEPLOY_REVISION=$1
  DEPLOYED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  export DEPLOYED_AT
  git checkout --quiet --detach "$1" &&
    python3 "$REPO/deploy/droplet/settings.py" "$ROOT/.env" "$STATE" &&
    compose pull --quiet --ignore-pull-failures backend llm-gateway database ntfy &&
    compose up -d --remove-orphans --wait --wait-timeout 240 &&
    docker exec "$CADDY" caddy validate --config /etc/caddy/Caddyfile &&
    docker exec "$CADDY" caddy reload --config /etc/caddy/Caddyfile &&
    docker exec "$CADDY" wget -qO /dev/null --header "Host: api.aghoghomena.com" \
      --header "X-Forwarded-Proto: https" http://repertoire-api:8000/about/
}

if apply "$new"; then
  echo "$new" >"$STATE/current"
  rm -f "$STATE/failed"
  docker image prune -af --filter "label=org.opencontainers.image.source=https://github.com/Edolor/Repertoire-BE" >/dev/null
  echo "deployed $new"
  exit 0
fi

echo "$new" >"$STATE/failed"
echo "failed to deploy $new" >&2
if [ -n "$current" ]; then
  apply "$current" && echo "restored $current" >&2
fi
exit 1
