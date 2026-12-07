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

# Phoenix too: if it cannot start, traces are dropped and nothing else changes.
sudo docker-compose -f docker-compose.prod.yml up -d phoenix \
  || echo "phoenix did not start; the assistant runs without tracing"

# Umami the same way: if it cannot start, the site simply records no visits.
sudo docker-compose -f docker-compose.prod.yml up -d umami \
  || echo "umami did not start; the site runs without visit analytics"

echo "Waiting for database to be ready..."
sleep 10  # Ensure PostgreSQL starts before running migrations

echo "Restarting containers..."
sudo docker-compose -f docker-compose.prod.yml restart

echo "Deployment successful!"
