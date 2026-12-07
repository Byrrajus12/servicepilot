# ServicePilot

ServicePilot is an SMS service advisor and employee workspace for automotive dealerships. Customers can check, book, reschedule, or cancel appointments, receive reminders, report vehicle or service relationship changes, and leave feedback. Staff can answer advisor consultations, take over a conversation, send a reply, and hand the thread back to the advisor.

The React and TypeScript frontend uses Vite and TanStack Query. FastAPI serves the API. SQLAlchemy and Alembic manage PostgreSQL, which holds business records, work queues, and delivery status. The worker runs the OpenAI Agents SDK with GPT-6 Luna by default. The model interprets messages and drafts replies. The backend authorizes changes and commits them.

The DMS adapter uses mock dealership data in PostgreSQL. The guided experience uses synthetic data and simulated SMS. A separate Twilio adapter exists, but the public stack disables it and live carrier delivery is unverified.

## Local development

Use Docker with Compose, Node.js 22.12 or newer, and pnpm 10.20.0.

1. Copy `.env.example` to `.env` and set `POSTGRES_PASSWORD`. Set `OPENAI_API_KEY` to exercise advisor replies. To run the guided experience, set the following in `.env`.

   ```dotenv
   ENABLE_GUIDED_DEMO=true
   ENABLE_SMS_SIMULATION=true
   SMS_TRANSPORT=simulation
   STAFF_BROWSER_ORIGIN=http://127.0.0.1:5173
   FEEDBACK_ORIGIN=http://127.0.0.1:5173
   ```

2. From the repository root, start PostgreSQL, the API, and the worker. The one-shot `migrate` service runs `alembic upgrade head` before the API and worker start. The current migration head is `0013`.

   ```sh
   docker compose up -d --build
   docker compose ps -a
   docker compose logs migrate
   docker compose exec worker python -m servicepilot.worker --health
   ```

3. In a separate terminal, install and start the frontend. Vite proxies `/api` to FastAPI on port 8000. Keep the browser URL and configured origins identical. To use a different local backend address, set `SERVICEPILOT_API_ORIGIN` before starting Vite.

   ```sh
   cd frontend
   pnpm install --frozen-lockfile
   pnpm dev
   ```

Open [the guided experience](http://127.0.0.1:5173/experience) or [the local API docs](http://127.0.0.1:8000/docs).

To run the API and worker on the host, install uv and Python 3.12 or newer. Start PostgreSQL with `docker compose up -d --wait db` or use a dedicated development database. Set `DATABASE_URL` in `.env` to its `postgresql+asyncpg` connection URL and URL-encode the password if it is included in the URL.

```sh
uv sync --locked --python 3.12
uv run alembic upgrade head
uv run uvicorn servicepilot.main:app --reload
# In a separate terminal with the same settings
uv run python -m servicepilot.worker
```

### Guided experience

Choose one of eleven standalone scenarios or start the connected walkthrough. Maintenance, booking, rescheduling, the appointment reminder, and cancellation share one appointment journey. A booking from the maintenance reminder or a cancellation from the appointment reminder can complete the corresponding later stage. Standalone scenarios have their own records. Resetting the appointment journey starts a fresh generation and keeps the visit's accumulated usage.

**Open workspace** signs the visitor in as a fictional advisor for the active scenario. The consultation scenario opens the relevant thread so staff can enter an approved answer and see delivery status. The takeover scenario lets a staff member send a reply and return the thread to the advisor. **Back to demo** returns to the customer view.

### Employee workspace and local simulators

For a regular local employee account, keep `STAFF_BROWSER_ORIGIN` set to the frontend origin, then seed the development dealerships and create a manager. Bootstrap prompts for the password.

```sh
docker compose exec api python -m servicepilot.seed
docker compose exec api python -m servicepilot.staff.bootstrap cedar-ridge-motors manager "Service Manager"
```

Open [the Inbox](http://127.0.0.1:5173/inbox) and sign in as `manager` at `cedar-ridge-motors`. The workspace includes conversations, consultations, appointments, customer history, outreach, and dealership settings. Set `ENABLE_STAFF_SMS_DEMO=true` with simulation enabled and restart the API and worker to use **Customer SMS demo**. To create synthetic records with outreach due immediately, run:

```sh
docker compose exec api python -m servicepilot.lifecycle.demo cedar-ridge-motors all --multiple-vehicles
```

The lifecycle command also accepts `appointment`, `maintenance`, or `feedback` in place of `all`. Open the returned customer in the simulator. Feedback can be submitted through a survey link or by SMS. The first valid submission wins.

The API-key simulator and the local appointment API use a key per dealership. Set `DEALERSHIP_API_KEYS` to a JSON object mapping dealership slugs to keys. For the console simulator, set `SERVICEPILOT_API_KEY` in your PowerShell session to the matching key. For the staff console, use the employee credentials created above.

```powershell
.\scripts\Simulate-Sms.ps1
.\scripts\Simulate-Staff.ps1 -Dealership cedar-ridge-motors -Username manager
```

The API records inbound SMS and the queued advisor turn together. The worker processes turns, discovers eligible outreach, and sends through the delivery outbox. Consent commands such as `STOP` and `START` update messaging eligibility without a model call. The worker rechecks eligibility before sending. Appointment changes require confirmation of a specific proposal. A consultation follow-up is resolved when its reply is delivered.

For a separate Twilio integration, the development Compose file accepts `SMS_TRANSPORT=twilio`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_NUMBER_ROUTES`, and `SMS_PUBLIC_WEBHOOK_BASE_URL`. The number routes map E.164 numbers to dealership slugs. The adapter uses signed `POST /webhooks/twilio/sms` requests and per-message `POST /webhooks/twilio/status/{delivery_id}` callbacks. Keep this configuration separate from the public demo.

## Testing

Run the PostgreSQL-backed suite from the repository root. The Compose test service creates a separate `servicepilot_test` database and the suite uses temporary schemas. For host pytest, set `TEST_DATABASE_URL` to a dedicated PostgreSQL test database with schema creation permission and run `uv run --locked pytest`.

```sh
docker compose run --rm --build tests
```

Run the frontend checks from `frontend`.

```sh
pnpm typecheck
pnpm lint
pnpm test
pnpm build
```

Optional browser tests require Chromium. These run against synthetic API fixtures.

```sh
pnpm exec playwright install chromium
pnpm exec playwright test e2e/workspace.spec.ts e2e/lifecycle.spec.ts e2e/guided.spec.ts
```

From the repository root in PowerShell, `.\scripts\Verify-Phase7.ps1 -SkipBrowser -LiveModel` runs local verification and the staff follow-up and lifecycle evaluations. The live stages require a configured OpenAI key, write reports under `.tmp/`, and stop and restart the local worker around the evaluations. Add `-ConnectedBrowser` in place of `-SkipBrowser` when connected browser verification is required. For the regular employee browser flow, set `SERVICEPILOT_LIVE_USERNAME` and `SERVICEPILOT_LIVE_PASSWORD` in the test shell. Set `SERVICEPILOT_GUIDED_INVITE` if guided access requires a code. Keep reports and browser artifacts local.

## Public deployment

Use a dedicated, always-on Linux host with Docker Compose, a public DNS name pointing to the host, and inbound TCP 80 and 443. Caddy terminates HTTPS, serves the production frontend, and proxies same-origin `/api` requests to FastAPI. PostgreSQL has a persistent volume. Caddy is the only service with published ports. The API, worker, and migration job use the private Compose network. Keep the public stack on its own database and do not seed regular dealership accounts or import customer data.

```sh
cp deploy/public.env.example .env.public
chmod 600 .env.public
# Set DEMO_HOST (hostname only), POSTGRES_PASSWORD, and OPENAI_API_KEY.
docker compose --env-file .env.public -f compose.public.yml config --quiet
docker compose --env-file .env.public -f compose.public.yml up -d --build --wait --wait-timeout 180
docker compose --env-file .env.public -f compose.public.yml ps -a
docker compose --env-file .env.public -f compose.public.yml logs migrate worker
docker compose --env-file .env.public -f compose.public.yml exec api alembic current
curl --fail "https://YOUR_DEMO_HOST/api/ready"
curl --fail "https://YOUR_DEMO_HOST/inter-OFL.txt"
```

The migration job must succeed before startup. Public readiness checks database access, the guided schema, and the worker heartbeat. Back up PostgreSQL before upgrades and retain the Caddy data volume across restarts. Keep Caddy as the Internet-facing ingress. The API trusts forwarded client addresses from Caddy's fixed private IP, so update the trusted IP alongside any network change.

Visitor and guided employee cookies are Secure, HttpOnly, and host-only. Access is scoped to the synthetic visit and active workspace. Guided survey access requires both the survey token and its originating visit. Public mode permits guided, scoped staff, and feedback routes and blocks regular sign-in, development simulation and dealership API routes, Twilio webhooks, and API docs. All public SMS uses the simulation transport.

### Capacity and operating limits

| Limit | Default |
| --- | --- |
| Visit lifetime | 120 minutes |
| Accepted SMS and staff resumption requests | 65 combined per visit |
| Customer SMS length | 500 characters |
| Resets | 8 per visit |
| New and active visits | 30 new per hour, 15 active |
| Retained records | Up to 1,000 run records and 1,000 visit records |
| HTTP requests per client IP | 8 session-start attempts and 180 other guided, staff, or feedback requests per minute |
| Guided writes per visit | 30 per minute |
| Proxied API request body | 16 KB |

A visitor can use a fresh visit when capacity permits. Each accepted turn can use multiple model requests, including tool turns, follow-up checks, and retries. Use a dedicated OpenAI project key, configure spend alerts or hard enforcement, and set `DEMO_INVITE_CODE` if access should require an invitation. The application limits activity. Dollar limits are configured in the OpenAI project.

### Referral links and private reports

Share a link such as [`https://smsagent.saibyrraju.com/experience?ref=demo01`](https://smsagent.saibyrraju.com/experience?ref=demo01). Use an opaque code of 1–32 lowercase letters, digits, hyphens or underscores, beginning with a letter or digit. Keep any code-to-recipient mapping privately. A referred opening is recorded when the browser loads the guided app and has its demo cookie, even if the visitor never starts a scenario. Opening the same link with the same cookie counts once. Each link opened with that cookie can appear alongside the same visit. Starting a fresh session in the same tab renews the cookie and can add a new opening for the carried referral. A code provides no access privileges and browser attribution is ambiguous for link previews, automation and forwarded links.

From the deployment checkout over SSH, define this helper and use the UUID shown on the visit row.

```sh
sp() { docker compose --env-file .env.public -f compose.public.yml "$@"; }
sp exec -T api python -m servicepilot.guided.report list --limit 20
sp exec -T api python -m servicepilot.guided.report list --ref demo01
visit_id=00000000-0000-4000-8000-000000000001 # Replace with the reported UUID.
sp exec -T api python -m servicepilot.guided.report show "$visit_id"
(umask 077; sp exec -T api python -m servicepilot.guided.report show "$visit_id" --json > "visit-$visit_id.json")
```

`opening only` means no retained visit matches the browser. A visit can also exist before any interaction is observed. Engagement is the elapsed time between the first retained scenario start and the latest recorded visitor activity. It is an estimate, and a single observed action gives zero seconds. Counts cover retained records and omit seeded customer messages. Connected progress can include steps completed through another stage. Existing walkthrough messages have no individual stage label. Reports cover persisted activity and delivery or execution failures, so client errors and actions without a durable record may be unavailable. Keep exports private and delete them on the same retention schedule.

### Retention and scheduled maintenance

Visits expire independently of storage retention. The default retention window is 24 hours after the visit ends or expires, or after a scenario is reset. An opening without a visit is eligible for cleanup after the window elapses from opening. For seven days, edit `.env.public` and set `DEMO_RETENTION_HOURS=168`. Apply the environment change with the deployment update below.

Run maintenance manually from the deployed checkout with `sudo bash deploy/maintain-guided.sh`. For hourly maintenance, install these systemd units from that checkout after updating the deployment.

```sh
repo="$(pwd -P)"
sudo tee /etc/systemd/system/servicepilot-guided-maintenance.service >/dev/null <<EOF
[Unit]
Description=ServicePilot guided demo cleanup
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
WorkingDirectory=$repo
ExecStart=/bin/bash "$repo/deploy/maintain-guided.sh"
EOF
sudo tee /etc/systemd/system/servicepilot-guided-maintenance.timer >/dev/null <<'EOF'
[Unit]
Description=Run ServicePilot guided demo cleanup hourly

[Timer]
OnCalendar=hourly
RandomizedDelaySec=5m
Persistent=true

[Install]
WantedBy=timers.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now servicepilot-guided-maintenance.timer
systemctl list-timers --all servicepilot-guided-maintenance.timer
sudo journalctl -u servicepilot-guided-maintenance.service -n 50 --no-pager
```

The script locks out overlapping maintenance, checks whether cleanup is due, and defers while guided visits are active. When cleanup runs, it briefly stops the API and worker, rechecks for active visits, drains the existing bounded cleanup batches and restarts both services even if cleanup fails. PostgreSQL and Caddy stay up with their existing volumes. Longer retention and repeated deferral leave more records in storage. If new sessions start hitting capacity, use a quieter maintenance window or shorten retention. Avoid running a deployment at the same time as maintenance.

### Updating this deployment

After the reviewed changes are committed and available on the deployment branch, run from the production checkout.

```sh
(
  set -eu
  umask 077
  sp() { docker compose --env-file .env.public -f compose.public.yml "$@"; }
  git pull --ff-only
  sp config --quiet
  mkdir -p "$HOME/servicepilot-backups"
  backup="$HOME/servicepilot-backups/servicepilot-$(date -u +%Y%m%dT%H%M%SZ).dump"
  sp exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$backup"
  test -s "$backup"
  sp build migrate api worker web
  sp up -d --no-build --wait --wait-timeout 180
  sp exec -T api alembic current
  curl --fail --show-error https://smsagent.saibyrraju.com/api/ready
)
```

Expect Alembic `0014 (head)` for this update. Backups can contain transcripts. Keep them private and expire them under the same retention policy. For local verification without Playwright or live-model calls, run `.\scripts\Verify-Phase7.ps1 -SkipBrowser -PublicBuild` in PowerShell from the repository root.

The bundled Inter font includes its SIL Open Font License and copyright notice in `frontend/public/inter-OFL.txt`.
