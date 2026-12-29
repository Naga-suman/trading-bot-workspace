# Deploying to the Contabo server

Everything runs with Docker Compose on one server:

| Container | What it is | Reachable from |
|---|---|---|
| `postgres` | PostgreSQL 16 with pgvector | the Docker network only |
| `redis` | Redis 7, data kept on disk | the Docker network only |
| `flyway` | applies kite-connect-analysis migrations once, then exits | — |
| `kite`, `analysis`, `logs`, `news`, `ai` | the five Python services | the Docker network only |
| `ui` | the built UI on nginx, forwarding `/svc/...` to the services | **port 80 on the internet** |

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

Open `http://<server-ip>/`. The access key is `SERVICE_API_KEY` from `.env`.

## 5. Zerodha (Kite) login

In the Kite developer console, set the app's **Redirect URL** to

```
http://<server-ip>/kite/callback
```

Kite access tokens expire every morning, so log in from the UI each trading day.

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

The UI is served over plain HTTP on the server's IP, so the access key travels unencrypted.
Until there is a domain with HTTPS, either:

- allow port 80 only from your own IP in the Contabo control panel's firewall, or
- skip port 80 entirely: set `UI_PUBLIC_PORT=127.0.0.1:8080` in `.env` and open it through
  an SSH tunnel: `ssh -L 8080:localhost:8080 root@<server-ip>`, then `http://localhost:8080`
  (the Kite redirect URL then becomes `http://localhost:8080/kite/callback`).

With a domain, add a Caddy container in front of `ui` for automatic HTTPS and change the
Kite redirect URL to `https://<domain>/kite/callback`.
