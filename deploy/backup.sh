#!/usr/bin/env bash
# Dump the database to deploy/backups/trading-<date>.dump and keep the last 14.
# Schedule it daily:  crontab -e  ->  30 2 * * * /opt/trading-bot/deploy/backup.sh >> /var/log/trading-backup.log 2>&1
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p backups
file="trading-$(date +%Y%m%d-%H%M).dump"
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f "/backups/'"$file"'"'
ls -1t backups/trading-*.dump | tail -n +15 | xargs -r rm --
echo "Saved backups/$file"
