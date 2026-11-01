# TicketBox: event ticket booking platform

A real-world style ticket booking web app for concerts, comedy shows and conferences, with **demo money only**. It's built as the project you'll deploy, operate, scale, break and secure during the DevOps roadmap.

The application code was written with AI assistance. All the infrastructure around it (servers, Docker, CI/CD, Terraform, Kubernetes, monitoring, security) is yours to build.

## What it does

**Customers**
- Browse and search upcoming events by name, venue and city
- Pick seats on a live seat map; seats are held for 10 minutes while paying
- Pay with a fake gateway (UPI, card or netbanking) and choose the outcome: success, declined or insufficient funds
- Get a QR-code ticket, a tax-invoice style receipt (printable / save as PDF) and an email with both
- Track every booking step on a timeline: held, payment failed, paid, ticket issued, emailed, checked in, cancelled, refunded
- Cancel before the event for an automatic (demo) refund

**Organizers**
- Create events, define seat layouts with prices per section, upload posters
- Publish or cancel events; cancelling refunds every booking automatically in the background
- See sales, revenue and check-ins; download sales as CSV
- Check tickets in at the venue gate; a ticket can't be used twice

**Admins**
- Overview of users, events, bookings, money collected, refunds and failed payments
- Manage user roles and deactivate accounts
- Find any booking by email, booking id, ticket code or invoice number
- Audit log of who did what, from which IP

## Architecture

```
            browser
               │
        (later: nginx, HTTPS)
               │
     ┌─────────▼──────────┐        ┌──────────────┐
     │  web app (uvicorn) │───────►│  PostgreSQL  │  users, events, seats, bookings,
     │  app/main.py       │        └──────▲───────┘  payments, timeline, audit log
     └─────────┬──────────┘               │
               │ queue jobs               │
        ┌──────▼──────┐          ┌────────┴───────┐
        │    Redis    │◄─────────│     worker     │  emails, QR tickets,
        │ queue,cache,│          │ app/worker.py  │  bulk refunds
        │ rate limits │          └────────────────┘
        └─────────────┘
     scheduled every minute: python -m app.cli release-expired-holds
```

| Piece | Why it exists |
|---|---|
| PostgreSQL | The source of truth. Row locks (`SELECT ... FOR UPDATE`) make double-booking impossible. |
| Redis | Background job queue (RQ), a short cache for event listings, and rate limiting for logins and payments. If Redis is down, caching and rate limiting fail open and are logged; the queue needs it. |
| Worker | Slow or unreliable work (sending email, refunding a whole cancelled event) runs here, with retries, instead of inside a web request. |
| Scheduled command | Frees seats from unpaid bookings whose 10-minute hold ran out. |
| Storage | Posters go to local disk in development, S3 in production (`TB_STORAGE_BACKEND=s3`). |

## Project layout

```
app/
  main.py            web app setup: middleware, error pages, routes
  config.py          all settings, read from TB_* environment variables
  models.py          database tables
  services/          business logic (bookings, events, users, audit) — no web code
  routes/            web pages and the JSON API
  templates/ static/ HTML, CSS, a little JavaScript
  jobs.py worker.py  background jobs and the worker process
  payments.py        payment gateway interface + the fake gateway
  storage.py         poster uploads (local or S3)
  emailer.py         email (console, SMTP, or memory for tests)
  cli.py             admin commands
migrations/          database schema changes (Alembic)
tests/               automated tests (need Postgres and Redis)
```

## Run it on Ubuntu (WSL) without Docker

These steps are deliberately manual. Later you'll automate every one of them.

```bash
# 1. System packages
sudo apt update
sudo apt install -y python3 python3-venv python3-pip postgresql redis-server git

# 2. Start the services (WSL on Ubuntu 26.04 uses systemd)
sudo systemctl enable --now postgresql redis-server

# 3. Database user and databases
sudo -u postgres psql -c "CREATE USER ticketing WITH PASSWORD 'ticketing';"
sudo -u postgres psql -c "CREATE DATABASE ticketing OWNER ticketing;"
sudo -u postgres psql -c "CREATE DATABASE ticketing_test OWNER ticketing;"

# 4. Get the code and install Python packages
git clone https://github.com/Yashwanth-dev-ops/ticket-booking-app.git
cd ticket-booking-app
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

# 5. Settings
cp .env.example .env          # then edit it; never commit .env

# 6. Create the tables, then add demo data
alembic upgrade head
python -m app.cli seed-demo

# 7. Run the web app (terminal 1)
uvicorn app.main:app --reload --port 8000

# 8. Run the worker (terminal 2, same folder, venv activated)
python -m app.worker
```

Open http://localhost:8000 and log in with `customer@demo.local`, `organizer@demo.local` or `admin@demo.local`, password `demo-password-123`.

Free seats from expired holds (later you'll schedule this with cron or a systemd timer):

```bash
python -m app.cli release-expired-holds
```

Create a real admin account:

```bash
python -m app.cli create-admin --email you@example.com --name "Your Name"
```

## Tests

```bash
python -m pytest -q
```

The tests use the `ticketing_test` database and Redis database 15, and wipe them on every run. They cover the full booking flow, payment failures, refunds, check-in, permissions, uploads, and a concurrency test where 8 customers fight for the same seat at the same moment (exactly one must win).

## Settings

Everything is configured with environment variables; see `.env.example` for the full list. The important ones:

| Variable | Meaning |
|---|---|
| `TB_ENV` | `development`, `production` or `test`. In production the app refuses to start with unsafe settings. |
| `TB_SECRET_KEY` | Signs login sessions. Must be long and random in production. |
| `TB_DATABASE_URL` | PostgreSQL connection string |
| `TB_REDIS_URL` | Redis connection string |
| `TB_STORAGE_BACKEND` | `local` or `s3` (plus `TB_S3_BUCKET`, `TB_S3_REGION`) |
| `TB_EMAIL_BACKEND` | `console` (prints to the log) or `smtp` (plus `TB_SMTP_*`) |
| `TB_SESSION_COOKIE_SECURE` | `true` once the site is served over HTTPS |
| `TB_LOG_JSON` | `true` for one JSON object per log line (for log tools) |

## Built-in operations features

| Endpoint / feature | Use |
|---|---|
| `GET /healthz` | Liveness: the process is running |
| `GET /readyz` | Readiness: database and Redis reachable (503 if not) |
| `GET /metrics` | Prometheus metrics: request counts and latency per route, seat holds, payments, bookings, background jobs |
| `X-Request-ID` header | Every response has one, and every log line during that request carries it |
| `GET /api/docs` | Interactive API documentation |
| Structured logs | JSON lines on stdout |
| Graceful degradation | Cache and rate limiter keep the site up if Redis has trouble |

## Your part (the DevOps roadmap)

None of these exist yet, on purpose:

- systemd service files for the web app and the worker, and a timer for `release-expired-holds`
- nginx in front of the app, HTTPS
- A Dockerfile and docker-compose for local development
- CI pipeline: tests, image build, security scan, deploy
- Terraform for AWS (and later Azure)
- Kubernetes manifests / Helm chart, Argo CD
- Prometheus, Grafana dashboards, alerts
- Backups and a tested restore
- Secrets management, image signing, policies
