# Deploying to the Contabo server

Everything runs with Docker Compose on one server:

| Container | What it is | Reachable from |
|---|---|---|
| `postgres` | PostgreSQL 16 with pgvector | the Docker network only |
| `redis` | Redis 7, data kept on disk | the Docker network only |
| `flyway` | applies kite-connect-analysis migrations once, then exits | — |
| `kite`, `analysis`, `logs`, `news`, `ai` | the five Python services | the Docker network only |
| `https` | Caddy: HTTPS for the website, certificate renewed automatically | **ports 443 and 80 on the internet** (80 only redirects) |
| `ui` | the built UI on nginx, forwarding `/svc/...` to the services | this server only (`127.0.0.1:8080`) |

Each service creates its own tables on start: Flyway for kite, Alembic for news, ai and logs.
The database starts empty: no data is copied from Supabase.

## 1. Prepare the server (once)

SSH in as root (Ubuntu 22.04/24.04):

```bash
apt update && apt -y upgrade
curl -fsSL https://get.docker.com | sh          # Docker Engine + Compose plugin
timedatectl set-timezone Asia/Kolkata

# Firewall: SSH and HTTP only. (Ports published by Docker bypass ufw, which is
# why the compose file publishes nothing but the UI.)
ufw allow OpenSSH && ufw allow 80/tcp && ufw --force enable
```

## 2. Get the code

The repos are cloned side by side, the same layout as on the dev PC.
If the repos are private, `git` asks for a username and a GitHub token
(github.com → Settings → Developer settings → Fine-grained tokens, read-only *Contents*
on these repos). `git config --global credential.helper store` keeps it.

```bash
git clone https://github.com/Naga-suman/trading-bot-workspace.git /opt/trading-bot
cd /opt/trading-bot/deploy
```

The branch each service deploys from is listed at the top of `update.sh`. Change it there
(for example to `main` once the feature branches are merged).

## 3. Settings

From the dev PC (PowerShell, in the `Ai-trading-bot` folder), copy the shared `.env` up:

```powershell
scp .env root@<server-ip>:/opt/trading-bot/deploy/.env
```

Then on the server, add the database password (letters and digits only; it goes into a URL):

```bash
echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" >> /opt/trading-bot/deploy/.env
echo "PUBLIC_HOST=<server-ip>" >> /opt/trading-bot/deploy/.env   # the address HTTPS is served on
chmod 600 /opt/trading-bot/deploy/.env
```

You don't need to edit the database, Redis or `*_API_URL` lines in that file:
`docker-compose.yml` replaces them with the server's own values. Everything else
(Kite keys, AI keys, `DRY_RUN`, limits) is used as it is. Review `DRY_RUN` before going live.

## 4. Start

```bash
cd /opt/trading-bot/deploy
./update.sh
```

The first build takes 10–15 minutes: news-signals downloads PyTorch and bakes in the
FinBERT and embedding models (the image is about 2.5 GB). Later updates are much faster.

Open `https://<server-ip>/`. The access key is `SERVICE_API_KEY` from `.env`.

## 5. Zerodha (Kite) login

In the Kite developer console, set the app's **Redirect URL** to

```
https://<server-ip>/kite/callback
```

Kite access tokens expire every morning, so log in from the UI each trading day.

## Access

### UI and services

Everything is reached through the UI's address. nginx forwards `/svc/<name>/...` to the
service, so the services themselves stay off the internet.

| What | URL |
|---|---|
| UI | https://194.163.190.222/ |
| kite-connect-analysis | https://194.163.190.222/svc/kite/docs |
| analysis-service | https://194.163.190.222/svc/analysis/docs |
| ai-trade-decision-service | https://194.163.190.222/svc/ai/docs |
| news-signals | https://194.163.190.222/svc/news/docs |
| logging-service | https://194.163.190.222/svc/logs/docs |

`/svc/<name>/health` answers without a key. Endpoints that need one take the
`X-API-Key: <SERVICE_API_KEY>` header; in the docs page, use **Authorize**.

### Database access

By default Postgres listens only on the server's loopback (`127.0.0.1:5432`), so it is
reached through SSH, with the same key used to log in.

**Direct access instead** (no SSH): add `POSTGRES_PUBLIC_PORT=5432` to `.env` and run
`docker compose up -d postgres`. Then connect to `194.163.190.222:5432` with the values
below. Anyone on the internet can then try passwords, so keep `POSTGRES_PASSWORD` long and
random, and ideally allow 5432 only from your own IP in the Contabo firewall. Docker
opens published ports itself, so `ufw` on the server does not block them.

| Setting | Value |
|---|---|
| Host / port | `localhost` / `5432` (as seen from the server) |
| Database | `trading` |
| User | `trading` |
| Password | `POSTGRES_PASSWORD` in `/opt/trading-bot/deploy/.env` on the server |
| SSL | off (the SSH tunnel encrypts the connection) |

Read the password on the server: `grep ^POSTGRES_PASSWORD= /opt/trading-bot/deploy/.env`

**DBeaver / pgAdmin / DataGrip**: create a PostgreSQL connection with the values above,
and on its **SSH** tab: host `194.163.190.222`, port `22`, user `root`, authentication
*public key*, key file `C:\Users\Naga\.ssh\contabo`.

**Any other tool**: open a tunnel in a terminal and leave it running,

```powershell
ssh -i $HOME\.ssh\contabo -N -L 15432:127.0.0.1:5432 root@194.163.190.222
```

then connect to `localhost:15432` (15432, so it can't clash with a Postgres on your PC):
`postgresql://trading:<password>@localhost:15432/trading`.

Tables by owner: `public` holds kite-connect-analysis (Flyway) and news-signals (Alembic)
tables; ai-trade-decision-service uses schema `ai_decisions` and logging-service `activity`.

## Scheduled market scan

`market-scan.sh` runs from root's crontab every 10 minutes on weekdays:

```
*/10 9-14 * * 1-5  /opt/trading-bot/deploy/market-scan.sh >> /var/log/market-scan.log 2>&1
```

Each run ranks the NIFTY 500 by their indicators (the Analysis page's Market scan) and
sends the strong setups to the AI panel: up to 10 "Strong bullish" stocks for a BUY and
up to 10 "Strong bearish" ones for an intraday SELL (short first, bought back the same
day by the stop-loss, the target, an AI exit or the 15:15 square-off). A stock is sent
at most once a day, so a run only sends setups that are new today. It runs
only while the AI bot opens new positions (09:15-14:45 IST, trading days, by the AI
service's own calendar) and never twice at once. A run takes about 5 minutes.

- Log: `tail -f /var/log/market-scan.log`
- Run one now, scan only: `docker compose run --rm -e SCAN_SEND=false scanner`
- Settings in `.env`: `SCAN_INDEX=nifty50` (default `nifty500`), `SCAN_TOP_N=5` (default 10, each way)
- Pause it: comment out the crontab line (`crontab -e`). The UI kill switch stops the
  bot from entering any trade, scanned or not.

## Everyday commands

Run these in `/opt/trading-bot/deploy`:

```bash
./update.sh                          # pull all repos, rebuild what changed, restart
docker compose ps                    # status and health
docker compose logs -f ai            # follow one service's log (kite, analysis, logs, news, ai, ui)
docker compose restart news          # restart one service
docker compose down                  # stop everything (data stays in the volumes)
./backup.sh                          # database dump into deploy/backups/
docker compose exec postgres psql -U trading trading     # SQL shell
```

To restore a dump: `docker compose exec -T postgres pg_restore -U trading -d trading --clean /backups/<file>.dump`.

Daily backups: `crontab -e` and add
`30 2 * * * /opt/trading-bot/deploy/backup.sh >> /var/log/trading-backup.log 2>&1`.
Copy dumps off the server now and then: they are lost with it.

## Security

The `https` container (Caddy, `Caddyfile`) serves the website over HTTPS and redirects `http://`.
It gets a free Let's Encrypt certificate for the server's IP address, valid about 6 days, and
renews it by itself. Ports 80 and 443 must stay open for that.

- `PUBLIC_HOST` in `.env` is the address the certificate is for. To move to a domain, point the
  domain at the server, change `PUBLIC_HOST`, run `docker compose up -d https`, and update the
  Kite redirect URL.
- Certificate problems: `docker compose logs https`.
