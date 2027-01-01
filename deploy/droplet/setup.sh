#!/usr/bin/env bash
# One-time server setup, safe to run again. Expects this repository at
# /opt/repertoire/repo, umami-server already set up in /opt/umami, and the
# settings in /opt/repertoire/.env. Starts nothing itself: deploy.sh does.
set -euo pipefail

root=/opt/repertoire
here=$root/repo/deploy/droplet

mkdir -p $root/state
install -d -m 700 $root/certs $root/backups
[ -f $root/.env ] && chmod 600 $root/.env

# Cloudflare's SSL mode is Full, which accepts a self-signed certificate here.
# Full (strict) would need a Cloudflare origin certificate in its place.
if [ ! -f $root/certs/origin.key ]; then
  (umask 077 && openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -subj "/CN=repertoire origin" \
    -addext "subjectAltName=DNS:api.aghoghomena.com" \
    -keyout $root/certs/origin.key -out $root/certs/origin.crt 2>/dev/null)
fi

docker network inspect edge >/dev/null 2>&1 || docker network create edge

mkdir -p /opt/edge
cp $here/edge/compose.yml $here/edge/Caddyfile /opt/edge/
(cd /opt/edge && docker compose config --quiet &&
  docker run --rm -v ./Caddyfile:/etc/caddy/Caddyfile:ro -v $here/caddy:/etc/caddy/api:ro -v $root/certs:/etc/caddy/api-certs:ro -v /opt/umami/repo/caddy:/etc/caddy/sites:ro -v /opt/umami/certs:/etc/caddy/certs:ro caddy:2-alpine caddy validate --config /etc/caddy/Caddyfile)

cp $here/repertoire-deploy.service $here/repertoire-deploy.timer /etc/systemd/system/
systemctl daemon-reload
echo "setup finished"
