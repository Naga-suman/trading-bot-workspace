#!/usr/bin/env bash
# Scheduled market scan: rank NIFTY 500 by indicators and send the best bullish stocks
# to the AI panel (each stock at most once a day). Cron, as root:
#   */10 9-14 * * 1-5  /opt/trading-bot/deploy/market-scan.sh >> /var/log/market-scan.log 2>&1
# Runs only while the AI bot opens new positions (its own calendar: weekdays, NSE
# holidays, 09:15-14:45 IST) with 10 minutes to spare, and never twice at once.
set -euo pipefail
cd "$(dirname "$0")"

exec 9>/run/lock/market-scan.lock
if ! flock -n 9; then
  echo "$(date -Is) previous scan still running; skipped"
  exit 0
fi

if ! docker compose exec -T ai python - <<'PY'
import sys
from datetime import UTC, datetime, timedelta
from app.config import Settings
from app.market_calendar import MarketCalendar

cal = MarketCalendar(Settings())
now = datetime.now(UTC)
# A scan takes about 5 minutes: skip if the entry window closes before it would finish.
sys.exit(0 if cal.in_entry_window(now) and cal.in_entry_window(now + timedelta(minutes=10)) else 1)
PY
then
  exit 0  # outside the AI's entry window: nothing to do, nothing to log
fi

echo "$(date -Is) market scan starting"
docker compose run --rm -T scanner
