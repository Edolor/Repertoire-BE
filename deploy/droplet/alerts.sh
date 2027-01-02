#!/usr/bin/env bash
# Makes the two ntfy logins. Run it in a terminal on the server; safe to run
# again. The phone's password is typed in and the API's token is written
# straight into the settings, so neither is shown.
#   alerts.sh          both logins, then restarts the API with the token
#   alerts.sh password a new password for the phone
set -euo pipefail

ROOT=${ROOT:-/opt/repertoire}
settings=$ROOT/.env
ntfy() { docker exec -i repertoire-ntfy-1 ntfy "$@"; }

if [ "${1:-}" = password ]; then
  docker exec -it repertoire-ntfy-1 ntfy user change-pass phone
  exit
fi

if ! grep -q '^user phone ' <<<"$(ntfy user list 2>&1)"; then
  echo "Choose a password for the ntfy app on your phone (user name: phone)."
  docker exec -it repertoire-ntfy-1 ntfy user add phone
fi
ntfy access phone site read-only >/dev/null 2>&1

if ! grep -q '^NTFY_TOKEN=.' "$settings"; then
  docker exec -e NTFY_PASSWORD="$(openssl rand -hex 24)" repertoire-ntfy-1 \
    ntfy user add --ignore-exists api >/dev/null 2>&1
  ntfy access api site write-only >/dev/null 2>&1
  token=$(ntfy token add --label=api api 2>&1 | grep -oE 'tk_[a-z0-9]+' | head -1)
  [ -n "$token" ] || { echo "ntfy gave no token" >&2; exit 1; }
  printf '\nNTFY_URL=http://ntfy\nNTFY_TOPIC=site\nNTFY_TOKEN=%s\n' "$token" >>"$settings"
  "$ROOT/repo/deploy/droplet/deploy.sh" --force | tail -1
fi
ntfy access 2>&1 | grep -v tk_
