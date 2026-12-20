# Setup note

From a clean clone to a running bot, database and dashboard, in Windows PowerShell. Synthetic data only.

## Prerequisites

Git; Python 3.12+ with [uv](https://docs.astral.sh/uv/); Node.js 22+ with npm; PostgreSQL 18 for the local checks only. Tested with Git 2.54.0, Python 3.14.7, uv 0.11.7, Node 24.15.0, npm 11.12.1 and PostgreSQL 18.3.

```powershell
git clone https://github.com/StegosaurusSaJaro/geco-order-agent.git; cd geco-order-agent
```

## Accounts and free tools

- **Telegram:** create a bot with `@BotFather` (`/newbot`). **GitHub:** hosts the repository.
- **Supabase:** free-tier project. **Google AI Studio:** free-tier API key, in a project with **no billing account** linked.
- **Open source:** python-telegram-bot, Google ADK, psycopg, openpyxl, xlrd, fpdf2, Next.js, React, Tailwind CSS, Recharts, ExcelJS, PostgreSQL.

## Environment variables

Never commit either file. At the repository root, run `Copy-Item .env.example .env` (macOS or Linux: `cp`) for the bot. Create `dashboard/.env.local` by hand for the dashboard.

| Variable | File | Where it comes from |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | both | `@BotFather`; the dashboard uses it for staff replies |
| `SUPABASE_DB_URL` | `.env` | Supabase **Connect**: Postgres connection string with your database password |
| `GOOGLE_API_KEY` | `.env` | Google AI Studio; read by the Google library |
| `SUPABASE_URL` | `.env.local` | Supabase project URL |
| `SUPABASE_PUBLISHABLE_KEY` | `.env.local` | Supabase API keys: publishable, never secret |

Optional, with defaults in `load_settings` in `bot/geco_bot/config.py`: `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL`, `REVIEW_THRESHOLD_USD`, `QUANTITY_FACTOR`, `QUANTITY_MIN_HISTORY`, `POLL_SECONDS`, `FLOOD_MAX_MESSAGES`, `FLOOD_WINDOW_SECONDS`.

## Database

On a new Supabase project, run these in the **SQL Editor**, one file at a time: every file in `supabase/migrations/` in filename order, then `supabase/seed.sql`, then `supabase/stock.sql`. Never run `supabase/tests/` there.

## Link a test Telegram account

Start the bot (below) and send it `hi`. This starts a sign-up that records your Telegram ID. Find it in the SQL Editor:

```sql
select telegram_user_id, telegram_username, created_at from signups order by created_at desc limit 5;
```

Link it to `Kapé Corner` (café) or `Harbourline Hotel Manila` (hotel), which have no account yet:

```sql
update customers set telegram_user_id = <YOUR_TELEGRAM_USER_ID> where name = 'Kapé Corner';
```

## Run the bot

In its own terminal, from the repository root, run one copy per bot token:

```powershell
cd bot; uv sync; uv run python -m geco_bot.main
```

After linking, send `2 bags arabica tmr`; expect a priced draft with Confirm and Cancel buttons.

## Run the bot on a server

The live bot runs on one Google Cloud `e2-micro` (Debian 12, 30 GB disk), which is inside Google's free tier. Any small Linux machine works the same way. Stop every other copy first, because Telegram allows one listener per bot token.

1. Create the machine:

   ```bash
   gcloud compute instances create ism-order-bot --zone us-central1-a --machine-type e2-micro --image-family debian-12 --image-project debian-cloud --boot-disk-size 30GB --boot-disk-type pd-standard
   ```

2. On the machine, add swap (1 GB of memory is tight for the AI libraries), create a user with no admin rights, install `uv`, and install the bot at a release commit:

   ```bash
   sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   sudo apt-get update && sudo apt-get install -y git curl
   sudo useradd --system --create-home --home-dir /opt/bot --shell /bin/bash bot
   sudo -u bot -H bash -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
   sudo -u bot -H bash -c 'cd /opt/bot && git clone https://github.com/StegosaurusSaJaro/geco-order-agent.git app && cd app && git checkout --detach <release commit> && cd bot && ~/.local/bin/uv sync --frozen'
   ```

3. Copy your `.env` up from your own computer, then let only the bot's user read it:

   ```bash
   gcloud compute scp --zone us-central1-a .env ism-order-bot:/tmp/bot.env
   sudo mv /tmp/bot.env /opt/bot/app/.env && sudo chown bot:bot /opt/bot/app/.env && sudo chmod 600 /opt/bot/app/.env
   ```

4. Save this as `/etc/systemd/system/ism-bot.service`. It starts the bot at boot and restarts it 10 seconds after a crash:

   ```ini
   [Unit]
   Description=Iloilo Superb Mart order bot
   After=network-online.target
   Wants=network-online.target

   [Service]
   User=bot
   WorkingDirectory=/opt/bot/app/bot
   ExecStart=/opt/bot/.local/bin/uv run --frozen python -m geco_bot.main
   Restart=always
   RestartSec=10

   [Install]
   WantedBy=multi-user.target
   ```

5. Start it and check the log for `Application started`:

   ```bash
   sudo systemctl daemon-reload && sudo systemctl enable --now ism-bot
   sudo journalctl -u ism-bot -f
   ```

To release a new version, check out the new commit in `/opt/bot/app` as the `bot` user, run `uv sync --frozen` in `bot/`, then `sudo systemctl restart ism-bot`. Load any new migration on Supabase first.

## Run the dashboard

In Supabase **Authentication**, add a confirmed email and password user (the staff login) and turn off public sign-ups: every signed-in user gets staff access. In a second terminal from the repository root:

```powershell
cd dashboard; npm ci; npm run build; npm start
```

At `✓ Ready in`, open `http://localhost:3000` and sign in. `Ctrl+C` stops either program.

## Check it works

No cloud credentials needed. Run each from the repository root.

- **Database** (Windows, default PostgreSQL 18 folder): `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/check-db.ps1` ends with `CHECK-DB PASS`.
- **Bot tests:** `cd bot; uv sync; uv run pytest tests` ends with `passed` and no failures.
- **Dashboard build:** `cd dashboard; npm ci; npm run build` prints a `Route (app)` table and no error.

## Troubleshooting

**`npm start` fails with `EADDRINUSE`, or the page shows old behaviour after a rebuild.** An earlier `next start` is still running and still answers on the port. Find it:

```powershell
$id = (Get-NetTCPConnection -LocalPort 3000 -State Listen).OwningProcess | Select-Object -Unique
Get-CimInstance Win32_Process -Filter "ProcessId=$id" | Select-Object ProcessId, CommandLine
```

If the command line shows this project's old `next start`, run `Stop-Process -Id $id`, then `npm start` again.
