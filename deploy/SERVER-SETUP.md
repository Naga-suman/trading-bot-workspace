# Contabo server setup log

Every command used to set up the production server, in the order it was run.
Use it to understand what is on the server, or to build a new one the same way.
For day-to-day operation see [README.md](README.md).

| | |
|---|---|
| Server | Contabo VPS `vmi3884531`, IP `194.163.190.222` |
| OS | Ubuntu 24.04.5 LTS, 6 cores, 11 GB RAM, 193 GB disk |
| App folder | `/opt/trading-bot` |
| Set up | 2026-12-29 |

Commands marked **PC** run in PowerShell (or Git Bash) on the dev PC, in the
`Ai-trading-bot` folder. Commands marked **server** run as `root` on the server.

---

## Step 1. Key-based SSH login

Logging in with a key instead of the root password lets scripts connect without
typing a password, and lets password login be turned off later.

**PC**: create a key used only for this server (no passphrase):

```powershell
ssh-keygen -t ed25519 -f $HOME\.ssh\contabo -C "contabo-trading-bot"
```

**PC**: copy the public key to the server (asks for the root password once):

```powershell
type $HOME\.ssh\contabo.pub | ssh root@194.163.190.222 "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys"
```

**PC**: check that the key works, and look at the machine:

```powershell
ssh -i $HOME\.ssh\contabo root@194.163.190.222 "hostname; . /etc/os-release; echo `$PRETTY_NAME; nproc; free -h; df -h /"
```

From now on, connect with `ssh -i $HOME\.ssh\contabo root@194.163.190.222`.
To shorten that to `ssh contabo`, add this to `C:\Users\Naga\.ssh\config`:

```
Host contabo
  HostName 194.163.190.222
  User root
  IdentityFile ~/.ssh/contabo
```

## Step 2. Updates, Docker, time zone, firewall

**server**:

```bash
export DEBIAN_FRONTEND=noninteractive
apt-get update && apt-get -y -o Dpkg::Options::=--force-confold upgrade   # OS updates
apt-get -y install git curl ca-certificates

curl -fsSL https://get.docker.com | sh       # Docker Engine + Compose plugin (official script)
systemctl enable --now docker                # start Docker now and on every boot

timedatectl set-timezone Asia/Kolkata        # logs and schedules in IST (market hours)

ufw allow OpenSSH                            # allow SSH first, so enabling the firewall can't lock us out
ufw allow 80/tcp                             # the UI
ufw --force enable
```

Check:

```bash
docker --version; docker compose version; date; ufw status
```

Result: Docker 29.10.2, Compose v5.8.1, time zone IST, firewall active with only
22 (SSH) and 80 (HTTP) open. Docker publishes only the UI's port 80; Postgres, Redis
and the services are not reachable from outside.

## Step 3. Read access to the private repo (news-signals)

All repos are public except `news-signals`. The server reads it with a **deploy key**:
a key that GitHub accepts for this one repo only, read-only.

**server**: create the key and tell git to use it for that repo:

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/news_signals_deploy -C "contabo-deploy-news-signals"

cat > ~/.ssh/config <<EOF
Host github-news-signals
  HostName github.com
  User git
  IdentityFile ~/.ssh/news_signals_deploy
  IdentitiesOnly yes
EOF
chmod 600 ~/.ssh/config
ssh-keyscan -t ed25519 github.com >> ~/.ssh/known_hosts

# Any https URL of news-signals now goes through that key, so update.sh needs no change.
git config --global url."github-news-signals:Naga-suman/news-signals".insteadOf "https://github.com/Naga-suman/news-signals"

cat ~/.ssh/news_signals_deploy.pub      # the line to add on GitHub
```

**GitHub** (browser): `news-signals` repo → **Settings → Deploy keys → Add deploy key**.
Title `contabo`, paste the public key, leave **Allow write access** unticked.

Check, on the **server**:

```bash
git ls-remote https://github.com/Naga-suman/news-signals.git HEAD
```

## Step 4. Get the code

**server**: the workspace repo, which holds `deploy/`:

```bash
git clone https://github.com/Naga-suman/trading-bot-workspace.git /opt/trading-bot
```

The six service repos go next to `deploy/`, on the branches listed at the top of
`deploy/update.sh`. `update.sh` clones them on its first run; the five public ones were
cloned by hand so their images could build while the deploy key was being added:

```bash
cd /opt/trading-bot
git clone --branch feature/kite-callback      https://github.com/Naga-suman/kite-connect-analysis.git     kite-connect-analysis
git clone --branch feature/murphy-calculators https://github.com/Naga-suman/analysis-service.git          analysis-service
git clone --branch main                       https://github.com/Naga-suman/logging-service.git           logging-service
git clone --branch feature/activity-log       https://github.com/Naga-suman/ai-trade-decision-service.git ai-trade-decision-service
git clone --branch feature/activity-log       https://github.com/Naga-suman/aitrading-bot-ui.git          trading-bot-ui
```

## Step 5. Settings file

**PC**: copy the shared `.env` (Kite, AI and other keys) to the server:

```powershell
scp -i $HOME\.ssh\contabo .env root@194.163.190.222:/opt/trading-bot/deploy/.env
```

**server**: convert Windows line endings, add a random database password, and make the
file readable by root only:

```bash
cd /opt/trading-bot/deploy
sed -i 's/\r$//' .env
printf '\n# Server database (set on the server)\nPOSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" >> .env
chmod 600 .env
```

The database password exists only in this file on the server. The database, Redis and
`*_API_URL` lines copied from the PC are not used: `docker-compose.yml` replaces them
with the server's own values.

## Step 6. Build the images

**server**: build the five services whose code is already there (runs in the background):

```bash
cd /opt/trading-bot/deploy
nohup docker compose build kite analysis logs ai ui > /root/build-1.log 2>&1 &
tail -f /root/build-1.log        # watch it; Ctrl+C stops watching, not the build
```

Result: all five built (about 4 minutes):

| Image | Size |
|---|---|
| `trading-bot/ui` | 75 MB |
| `trading-bot/kite` | 777 MB |
| `trading-bot/analysis` | 685 MB |
| `trading-bot/ai` | 330 MB |
| `trading-bot/logs` | 324 MB |

**server**: once the deploy key was on GitHub (step 3), clone news-signals and build it.
This one takes longest: it installs CPU-only PyTorch and bakes the FinBERT and
embedding models into the image, so the container starts without downloading them.

```bash
cd /opt/trading-bot
git clone --branch deploy/multi-cloud https://github.com/Naga-suman/news-signals.git news-signals
cd deploy
nohup docker compose build news > /root/build-2.log 2>&1 < /dev/null &
tail -f /root/build-2.log
```
