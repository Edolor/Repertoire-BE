#!/bin/bash
set -e

echo "Starting new deployment..."

echo "Executing fetch_env..."

cd /home/ec2-user/app/scripts
echo "Changing permission for dump_to_s3.sh"
chmod +x dump_to_s3.sh
echo "Successfully changed! Continuing..."

chmod +x fetch_env.sh  # Make script executable
./fetch_env.sh         # Generate .env file

mv /home/ec2-user/app/scripts/.env /home/ec2-user/app

echo "Completed fetch_env()... Continuing"

# Record this deploy for the console's Health page. It goes into .env, which
# fetch_env has just written fresh and docker-compose reads for the backend,
# so the new container starts with it. Chosen over a database write after
# migrations: that would race the backend's own migrate on start, and a
# database row would survive a deploy that never brought the new code up.
# A plain restart keeps these values; only a deploy changes them.
# The commit comes from CodeDeploy when the instance role may read it;
# without that the page shows the time alone.
REVISION=$(aws deploy get-deployment --deployment-id "${DEPLOYMENT_ID:-}" \
  --query "deploymentInfo.revision.gitHubLocation.commitId" --output text 2>/dev/null || true)
case "$REVISION" in
  *[!0-9a-f]*|"") REVISION="" ;;
esac
{
  # A blank line first, in case the file does not end with a newline.
  echo ""
  echo "DEPLOYED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "DEPLOY_REVISION=$REVISION"
} >> /home/ec2-user/app/.env

cd /home/ec2-user/app || exit 1

echo "Building and starting Docker containers..."

sudo docker-compose -f docker-compose.prod.yml up --build -d database backend nginx

# The assistant's gateway goes up on its own so a failed build or start
# leaves the rest of the API running; the assistant then answers 503.
sudo docker-compose -f docker-compose.prod.yml up --build -d llm-gateway \
  || echo "llm-gateway did not start; the API runs without the assistant"

# Phoenix and Umami start only once their settings are in .env. Without
# them each one exits on start, and `up -d` still reports success, so a
# `||` fallback never fires: the container restarts in a loop and takes
# memory from the API. An unconfigured one is removed instead, so the
# restart at the end cannot bring it back either.
set_in_env() {
  grep -Eq "^$1=.+" .env
}
SERVICES="database backend nginx llm-gateway"

if set_in_env PHOENIX_SECRET || grep -Eqi '^PHOENIX_ENABLE_AUTH=(false|0)$' .env; then
  if sudo docker-compose -f docker-compose.prod.yml up -d phoenix; then
    SERVICES="$SERVICES phoenix"
  else
    echo "phoenix did not start; the assistant runs without tracing"
  fi
else
  echo "PHOENIX_SECRET is not set; phoenix stays off"
  sudo docker-compose -f docker-compose.prod.yml rm -sf phoenix || true
fi

if set_in_env UMAMI_DATABASE_URL && set_in_env UMAMI_APP_SECRET; then
  if sudo docker-compose -f docker-compose.prod.yml up -d umami; then
    SERVICES="$SERVICES umami"
  else
    echo "umami did not start; the site runs without visit analytics"
  fi
else
  echo "UMAMI_DATABASE_URL or UMAMI_APP_SECRET is not set; umami stays off"
  sudo docker-compose -f docker-compose.prod.yml rm -sf umami || true
fi

echo "Waiting for database to be ready..."
sleep 10  # Ensure PostgreSQL starts before running migrations

echo "Restarting containers: $SERVICES"
# One argument per service, so the variable is left unquoted on purpose.
# shellcheck disable=SC2086
sudo docker-compose -f docker-compose.prod.yml restart $SERVICES

echo "Deployment successful!"
