#!/bin/bash
set -e

# Set environment variables
BASE_PATH="/home/ec2-user/app"
BACKUP_FILE="$BASE_PATH/web/db_backup.json"
FILE_NAME="db_backup.json"

# Run the dumpdata command inside the Docker container. The dump is a
# backup only: nothing loads it on start, and a restore is a manual
# loaddata (see "Restoring from a backup" in the readme). The assistant's
# tables stay out: a stored chunk that ingest_site has since recreated
# under a new id would make that loaddata fail. Its documents come back
# with ingest_site, and old conversations are meant to expire, not to be
# restored.
sudo docker exec -i app_backend_1 python manage.py dumpdata --exclude=auth.group --exclude=auth.permission --exclude=contenttypes --exclude=assistant --output=/home/app/web/db_backup.json

sudo docker cp app_backend_1:/home/app/web/$FILE_NAME $BASE_PATH/$FILE_NAME

# Check if dumpdata was successful
if [ $? -eq 0 ]; then
    echo "Database dump successful. Uploading to S3..."

    # Upload the file to S3
    aws s3 cp $BASE_PATH/$FILE_NAME s3://menaportfolio/database/$FILE_NAME

    # Check if upload was successful
    if [ $? -eq 0 ]; then
        echo "Backup uploaded to S3 successfully."
        # Tell the console's Health page the backup worked. Only after the
        # upload, and never allowed to fail the backup: if the backend is
        # down the page shows the backup as late, which is true enough.
        sudo docker exec -i app_backend_1 python manage.py heartbeat backup \
            || echo "Could not record the backup on the Health page."
    else
        echo "Error uploading to S3."
    fi
else
    echo "Error creating database dump."
fi
