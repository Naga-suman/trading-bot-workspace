#!/usr/bin/env bash
# Clone or update every repo next to this one, then build and (re)start the stack.
#   ./update.sh            pull all repos, rebuild what changed, restart
#   ./update.sh --no-pull  rebuild and restart from what is on disk
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$DEPLOY_DIR")"
OWNER="${GITHUB_OWNER:-Naga-suman}"

# folder  repo-name  branch to deploy
REPOS=(
  "kite-connect-analysis      kite-connect-analysis      feature/kite-callback"
  "analysis-service           analysis-service           feature/murphy-calculators"
  "logging-service            logging-service            main"
  "ai-trade-decision-service  ai-trade-decision-service  feature/activity-log"
  "news-signals               news-signals               deploy/multi-cloud"
  "trading-bot-ui             aitrading-bot-ui           feature/activity-log"
)

if [[ "${1:-}" != "--no-pull" ]]; then
  git -C "$ROOT" remote get-url origin &>/dev/null && git -C "$ROOT" pull --ff-only
  for entry in "${REPOS[@]}"; do
    read -r folder repo branch <<<"$entry"
    if [[ -d "$ROOT/$folder/.git" ]]; then
      echo "== $folder: updating $branch"
      git -C "$ROOT/$folder" fetch origin "$branch"
      git -C "$ROOT/$folder" checkout -q "$branch"
      git -C "$ROOT/$folder" merge --ff-only "origin/$branch"
    else
      echo "== $folder: cloning $branch"
      git clone --branch "$branch" "https://github.com/$OWNER/$repo.git" "$ROOT/$folder"
    fi
  done
fi

[[ -f "$DEPLOY_DIR/.env" ]] || { echo "Missing $DEPLOY_DIR/.env (see README.md)"; exit 1; }
grep -q '^POSTGRES_PASSWORD=.' "$DEPLOY_DIR/.env" || { echo "Set POSTGRES_PASSWORD in deploy/.env"; exit 1; }

cd "$DEPLOY_DIR"
docker compose up -d --build --remove-orphans
docker compose --profile jobs build scanner   # the scheduled market scan (market-scan.sh)
docker image prune -f >/dev/null
docker compose ps
