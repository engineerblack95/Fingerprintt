# Fingerprint Access Control & Visitor Monitoring

A production-quality biometric access-control system with **edge matching**. A
fingerprint terminal matches prints locally and reports only the *result* to
this server. Django stores profiles and encrypted templates, records every
entry, pushes live events to a React dashboard over WebSockets, and emails the
owner for each event.

Three identity categories are supported everywhere (UI, emails, logs):

| Category | Colour | Meaning |
| --- | --- | --- |
| `MEMBER` | 🟢 green | Registered family member / staff |
| `VISITOR` | 🔵 blue | Pre-enrolled, authorized visitor |
| `UNKNOWN` | 🔴 red | No match — unknown person / intruder |

> **Privacy by design:** the server never receives or stores fingerprint
> images. Templates are encrypted at rest with Fernet (AES-128-CBC + HMAC), and
> decrypted only in memory when a registered device syncs.

---

## Table of contents

1. [Architecture](#architecture)
2. [Repository layout](#repository-layout)
3. [Prerequisites](#prerequisites)
4. [PostgreSQL setup](#postgresql-setup)
5. [Backend setup](#backend-setup)
6. [Database, owner and demo data](#database-owner-and-demo-data)
7. [Run the backend](#run-the-backend)
8. [Frontend setup](#frontend-setup)
9. [Sign in](#sign-in)
10. [Verify real-time events and email](#verify-real-time-events-and-email)
11. [Device API examples](#device-api-examples)
12. [Slot registry, audit trail, confirmation popups and reports](#slot-registry-audit-trail-confirmation-popups-and-reports)
13. [Production deployment](#production-deployment)
14. [Troubleshooting](#troubleshooting)
15. [Further documentation](#further-documentation)

---

## Architecture

```
┌────────────────────────────┐        HTTPS + X-Device-API-Key
│  Fingerprint terminal      │  ───────────────────────────────┐
│  • sensor + buzzer         │                                 │
│  • local template store    │  POST /api/device/event/         │
│  • ON-DEVICE matching      │  GET  /api/device/templates/sync/│
└────────────────────────────┘  POST /api/device/heartbeat/    │
                                                               ▼
                                                  ┌─────────────────────────┐
                                                  │  Django 6 + DRF         │
                                                  │  PostgreSQL 17          │
                                                  │  Channels (WebSocket)   │
                                                  │  SMTP email             │
                                                  └───────────┬─────────────┘
                                                              │
                                   JWT + wss://ws/dashboard/  │
                                                              ▼
                                                  ┌─────────────────────────┐
                                                  │  React 19 + Vite        │
                                                  │  live feed + charts     │
                                                  │  members / logs / devices│
                                                  └─────────────────────────┘
```

**Flow for one entry**

1. The device scans a finger and matches it against its local templates.
2. It posts the result (`MEMBER`, `VISITOR` or `UNKNOWN`) to
   `/api/device/event/` with the device API key.
3. Django validates the event, creates an `EntryLog`, marks the device online,
   broadcasts an `entry_event` over the `dashboard` channel group, and sends the
   matching HTML email to the owner — after the DB transaction commits.
4. The React dashboard prepends a coloured card and refreshes its counters.

If the network is down the device buffers events and replays them later; Django
flags anything older than two minutes as `synced_from_device = true`.

---

## Repository layout

```
fingerprint/
├── backend/
│   ├── accounts/        # owner User model, JWT login/refresh/me, auth audit hooks
│   ├── audit/           # immutable AuditLog model, API, admin, record_audit()
│   ├── members/         # Member, FingerprintSlot registry, templates, CRUD, enroll
│   ├── devices/         # Device, DeviceCommand (target_slot), API-key auth, device endpoints
│   ├── logs/            # EntryLog, stats, report summary, CSV/PDF reports, Channels
│   ├── notifications/   # 3 HTML email templates + Brevo HTTPS API + settings audit
│   ├── config/          # settings, ASGI/WSGI, root URLs, pagination, errors
│   ├── media/           # uploaded profile photos (git-ignored)
│   ├── manage.py
│   ├── requirements.txt
│   ├── .env             # local secrets (git-ignored)
│   └── .env.example     # documented template
├── frontend/
│   ├── src/
│   │   ├── api/         # axios client with JWT refresh interceptor
│   │   ├── components/  # layout, cards, charts, modals, tables
│   │   ├── context/     # auth + toast providers
│   │   ├── hooks/       # useDashboardSocket (auto-reconnect)
│   │   ├── pages/       # Login, Dashboard, Members, Logs, Reports, Devices, Audit, 404
│   │   └── utils/       # formatting + status constants
│   ├── vite.config.js   # dev + preview proxy for /api, /media, /ws
│   └── package.json
├── README.md
├── DOCUMENTATION.md     # step-by-step build & technical reference
└── instructions.md      # original specification
```

---

## Prerequisites

- **Python 3.11+** (verified on Python 3.14)
- **PostgreSQL 14+** (verified on PostgreSQL 17)
- **Node.js 18+** and npm (verified with the bundled npm 10/11)
- Windows PowerShell, macOS or Linux shell

On Windows PowerShell, use `npm.cmd` instead of `npm` if script execution is
restricted (`npm.ps1 cannot be loaded`).

---

## PostgreSQL setup

Create the database once. Replace the password with your own.

```powershell
# psql must be on PATH (PostgreSQL bin folder)
$env:PGPASSWORD = "Paccy@100"
psql -U postgres -h localhost -c "CREATE DATABASE fingerprint_db;"
```

If the database already exists PostgreSQL returns an error — that is safe to
ignore.

The local `.env` is already configured for:

```
DB_NAME=fingerprint_db
DB_USER=postgres
DB_PASSWORD=Paccy@100
DB_HOST=localhost
DB_PORT=5432
```

> Change `DB_PASSWORD` in `backend/.env` to match your PostgreSQL password
> before running migrations.

---

## Backend setup

```powershell
cd X:\fingerprint\backend

# Optional but recommended: isolated virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### Environment variables

Copy the template and edit every value:

```powershell
Copy-Item .env.example .env
notepad .env
```

Required secrets:

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Django cryptographic signing |
| `DB_*` | PostgreSQL connection |
| `DEVICE_API_KEY` | Shared key sent by terminals as `X-Device-API-Key` |
| `TEMPLATE_ENCRYPTION_KEY` | Fernet key for fingerprint templates |
| `OWNER_*` | Bootstrap dashboard account |
| `OWNER_EMAIL` | Alert recipient |
| `EMAIL_*` | SMTP configuration |

Generate strong values:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(50))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

**Never reuse the example secrets and never commit `.env`.** The project
refuses to start without `DEVICE_API_KEY` and `TEMPLATE_ENCRYPTION_KEY`.

---

## Database, owner and demo data

```powershell
cd X:\fingerprint\backend

python manage.py migrate
python manage.py create_owner                 # uses OWNER_* from .env
python manage.py create_device --device-id FP-FRONT-01 --location "Front Door"
python manage.py create_device --device-id FP-SIDE-02  --location "Side Gate"

# Optional: realistic demo members, devices, encrypted templates and 7 days of logs
python manage.py seed_demo --force
```

`seed_demo --force` deletes existing members/logs and reseeds. Skip it if you
want to start with an empty system.

---

## Run the backend

```powershell
cd X:\fingerprint\backend
python manage.py runserver 0.0.0.0:8000
```

`daphne` is first in `INSTALLED_APPS`, so `runserver` serves **both HTTP and
WebSocket** traffic (ASGI). Do not run `runserver --noreload` behind a WSGI
server if you need live events.

Health check:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/devices/ -Headers @{ Authorization = "Bearer <token>" }
```

Django admin is available at <http://127.0.0.1:8000/admin/> using the owner
account.

---

## Frontend setup

```powershell
cd X:\fingerprint\frontend
npm.cmd install
npm.cmd run dev
```

Open <http://localhost:5173>.

`frontend/.env`:

```
VITE_API_BASE_URL=/api
VITE_WS_URL=                 # empty = same origin /ws/dashboard/
VITE_BACKEND_URL=http://localhost:8000
```

Vite proxies `/api`, `/media` and `/ws` to Django in both `dev` and
`preview` modes, so no CORS setup is needed in development.

Production build:

```powershell
npm.cmd run build
npm.cmd run preview          # serves dist/ on http://localhost:4173 with proxy
```

---

## Sign in

Use the credentials configured in `backend/.env` (`OWNER_USERNAME`,
`OWNER_PASSWORD`). The local development values are:

```
Username: Engineer
Password: Landload@100
```

Change these before deploying. Access tokens last 60 minutes; refresh tokens
last 7 days and rotate on use.

---

## Verify real-time events and email

### 1. Watch the dashboard

Sign in and open **Dashboard**. Keep the browser open.

### 2. Send a MEMBER event

```powershell
$key = (Get-Content .env | Select-String '^DEVICE_API_KEY=').ToString().Split('=',2)[1]
$body = @{
  device_id  = "FP-FRONT-01"
  status     = "MEMBER"
  member_id  = 6
  timestamp  = (Get-Date).ToUniversalTime().ToString("o")
} | ConvertTo-Json

Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/device/event/ `
  -Headers @{ "X-Device-API-Key" = $key } `
  -ContentType "application/json" -Body $body
```

A **green** card should appear instantly, the counters should increase, and the
backend console should print the HTML email (console email backend).

### 3. Send an UNKNOWN event

```powershell
$body = @{ device_id = "FP-FRONT-01"; status = "UNKNOWN"; member_id = $null } | ConvertTo-Json

Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/device/event/ `
  -Headers @{ "X-Device-API-Key" = $key } `
  -ContentType "application/json" -Body $body
```

A **red** card appears with only `UNKNOWN PERSON DETECTED`, the location and the
time — no personal data.

### 4. Test email delivery

```powershell
cd X:\fingerprint\backend
python manage.py send_test_email
```

With `EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend` the message
is printed to the terminal. Switch to SMTP in `.env` to send real mail:

```
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=your-address@gmail.com
EMAIL_HOST_PASSWORD=your-app-password
DEFAULT_FROM_EMAIL=Fingerprint Access <your-address@gmail.com>
OWNER_EMAIL=your-address@gmail.com
```

For Gmail, use a 16-character **App Password**, not your normal password.

---

## Device API examples

All device calls require the header:

```
X-Device-API-Key: <DEVICE_API_KEY>
```

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/device/event/` | Report a local match result |
| `GET` | `/api/device/templates/sync/?device_id=...` | Fetch templates updated since the last sync |
| `POST` | `/api/device/heartbeat/` | Report that the terminal is alive |
| `POST` | `/api/device/commands/` | Claim a queued dashboard enrollment command |
| `POST` | `/api/device/commands/result/` | Report command success/failure and sensor slot |

### Event payload

```json
{
  "device_id": "FP-FRONT-01",
  "status": "MEMBER",
  "member_id": 6,
  "hardware_slot": 6,
  "timestamp": "2026-11-07T09:30:00Z",
  "synced_from_device": false
}
```

Rules enforced by the server:

- `UNKNOWN` must send `member_id: null`.
- The firmware sends a generic `MEMBER` result plus the matched `hardware_slot`.
  The server resolves `Member.hardware_slot` (or the older `member_id` primary
  key) and records the person's real `MEMBER`/`VISITOR` status.
- If a stored sensor slot has no registered person, the event is recorded as
  `UNKNOWN` and the terminal shows `UNKNOWN PERSON` / `Access denied`.
- The device must be registered first.
- Timestamps more than 5 minutes in the future are rejected; events older than
  2 minutes are marked as buffered/offline syncs.

The response includes `role`, `role_display`, `lcd_line1` and `lcd_line2`. The
firmware uses those lines after a scan, so the LCD shows `MEMBER ACCESS`,
`VISITOR ACCESS` or `UNKNOWN PERSON` according to the assigned role.

### Heartbeat

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/device/heartbeat/ `
  -Headers @{ "X-Device-API-Key" = $key } `
  -ContentType "application/json" `
  -Body (@{ device_id = "FP-FRONT-01" } | ConvertTo-Json)
```

### Template sync

```powershell
Invoke-RestMethod "http://127.0.0.1:8000/api/device/templates/sync/?device_id=FP-FRONT-01" `
  -Headers @{ "X-Device-API-Key" = $key }
```

Response (abridged):

```json
{
  "count": 1,
  "failed": 0,
  "server_time": "2026-11-07T09:30:00+02:00",
  "templates": [
    {
      "template_id": 3,
      "member_id": 6,
      "username": "amina.k",
      "full_name": "Amina Keza",
      "role": "MEMBER",
      "template_data": "base64-encrypted-template-bytes",
      "updated_at": "2026-11-07T09:29:00+02:00"
    }
  ]
}
```

Only templates whose member is active are returned. `template_data` is the
decrypted **template** (never an image), base64-encoded for transport. Add
`&since=2026-11-01T00:00:00Z` for incremental syncs.

### Remote hardware enrollment (dashboard button)

An administrator signs in, opens **Devices**, optionally chooses the person this
finger belongs to, and presses the large **ENROLL FINGERPRINT** button on a
terminal. This queues a short-lived `ENROLL` command (default 180 seconds). When
a person is selected, the reported sensor slot is assigned to them so future
scans show their `MEMBER`/`VISITOR` role on the LCD:

```powershell
# Dashboard request (admin JWT)
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/devices/1/enroll/ `
  -Headers @{ Authorization = "Bearer <admin-access-token>" }
```

The ESP32 firmware polls both the local backend and Render while idle and runs
the exact same two-step AS608 enrollment as the physical push button. It also
checks the sensor before enrolling, so a finger already stored in any slot is
rejected instead of being enrolled twice. Results are reported back to the
server that issued the command:

```powershell
# Device claim (returns ENROLL once, then the command is DELIVERED)
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/device/commands/ `
  -Headers @{ "X-Device-API-Key" = $key } `
  -ContentType "application/json" `
  -Body (@{ device_id = "ESP32-01" } | ConvertTo-Json)

# Device result (hardware_slot required on success)
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/device/commands/result/ `
  -Headers @{ "X-Device-API-Key" = $key } `
  -ContentType "application/json" `
  -Body (@{ device_id = "ESP32-01"; command_id = 1; success = $true; hardware_slot = 4 } | ConvertTo-Json)
```

The dashboard shows the command as queued, running, completed (with sensor
slot), failed or expired. **Flash the updated `ESP32_Firmware/ESP32_Firmware.ino`**
with your real `WIFI_SSID`, `WIFI_PASSWORD` and `DEVICE_API_KEY` values for the
terminal to poll the queue. The firmware posts every scan/enrollment result to
**both** the local server and Render (when reachable), so both projects capture
the same real-time data. The physical button path remains unchanged and
supported.

Slot ownership is strict: an explicit target slot is only `RESERVED` while the
remote command is active and becomes `OCCUPIED` only after the device reports a
successful enrollment result. The `ENROLLED` event validates the slot but does
not consume it; failed, rejected or expired enrollments never leave a slot
permanently taken, and the firmware deletes the newly stored template from the
AS608 sensor when the server rejects or does not confirm the result.

Administrators can also **delete any taken slot** (assigned, unassigned or
legacy) from the dashboard “Fingerprint slots taken” card. The slot is removed
immediately from the dashboard, slot registry, `Member.hardware_slot` and
encrypted template copies, audited as `SLOT_DELETE`, while a short-lived
`DELETE_SLOT` command queues the terminal to erase the AS608 model with
`deleteModel(slot)`. Failed or expired sensor cleanup marks the command
failed/expired without restoring the already-deleted slot; any stale sensor
template can no longer grant access.

---

### Local PostgreSQL connection limit
If the local backend shows `FATAL: sorry, too many clients already`, leave
`DB_CONN_MAX_AGE=0` in `backend/.env` (the default), restart the local Django
server, and close idle PostgreSQL sessions. The backend now defaults to
non-persistent database connections and enables connection health checks so
dev-server/ASGI worker threads cannot exhaust PostgreSQL's connection limit.

## Slot registry, audit trail, confirmation popups and reports

These features are built on new migrations (`audit.0004` / `devices.0007` add
the slot-delete audit actions and `DELETE_SLOT` command choice, alongside the
earlier slot/audit migrations). Run them after pulling:

```powershell
cd backend
python manage.py migrate
```

### 1. One fingerprint per AS608 slot (`FingerprintSlot`)

- A new database table `members.FingerprintSlot` stores the permanent state of
  every sensor slot (1–127): `OCCUPIED`, `RESERVED`, owner member, device,
  command, source and timestamps.
- Existing `Member.hardware_slot` values and historical `ENROLLED` events are
  backfilled by migration `members.0004_backfill_fingerprint_slots`.
- Attempting to assign, enroll or reserve a taken slot returns `HTTP 400` with:
  `Slot N is already taken by <name>. Choose another free slot or clear that
  person's slot first.` A reserved slot returns a clear reserved-slot message.
- The member form shows free/taken state inline before saving; the Devices page
  lets administrators optionally choose a target slot 1–127 (leave blank for
  automatic next-free-slot). The firmware verifies the target slot on the
  sensor, rejects occupied slots, and deletes the sensor template if local and
  cloud sync both fail.
- `GET /api/fingerprint-slots/` returns the full 1–127 slot map. Admin remote
  enrollment can send `slot_number` (or `hardware_slot`) to reserve a specific
  free slot; the device receives `target_slot` in its command poll.
- `POST /api/fingerprint-slots/<slot>/delete/` deletes any taken slot
  immediately from the dashboard, database, member profile and encrypted
  template copies, queues physical AS608 erasure (admin/staff only) and
  `GET /api/fingerprint-slots/delete-commands/<id>/` reports live sensor
  cleanup status (pending/in-progress/completed/failed/expired). Historical
  `EntryLog` rows are preserved.

### 2. Immutable audit trail (`audit.AuditLog`)

- Records actor (`USER` / `DEVICE` / `SYSTEM`), action (`CREATE`, `UPDATE`,
  `DELETE`, `LOGIN`, `LOGIN_FAILED`, `REGISTER`, `PASSWORD_RESET`, `GRANT`,
  `DENY`, `ENROLL_QUEUE`, `ENROLL_START`, `ENROLL_SUCCESS`, `ENROLL_FAIL`,
  `SLOT_TAKE`, `SLOT_RELEASE`, `SLOT_CONFLICT`, `SLOT_DELETE_QUEUE`,
  `SLOT_DELETE`, `COMMAND_CLAIM`, `COMMAND_RESULT`, `SETTING_CHANGE`), target
  (`MEMBER`, `FINGERPRINT_SLOT`,
  `DEVICE`, `COMMAND`, `ENTRY_LOG`, `USER`, `SETTING`, `AUTH`, `SYSTEM`),
  outcome (`SUCCESS`, `FAILURE`, `DENIED`, `ERROR`), timestamp (UTC), source
  IP/device/channel, old → new JSON snapshots, reason and metadata.
- Every write path is covered: dashboard/API events, device scans, enrollment,
  slots, settings, and **Django admin changes** (entry logs, members, devices,
  commands, fingerprint templates and user accounts) through an audited-admin
  mixin. Password hashes and encrypted fingerprint template bytes are never
  stored in snapshots. Migration `audit.0002_auditlog_target_type_choices`
  adds the `ENTRY_LOG` / `USER` target types, and
  `audit.0003_backfill_django_admin_actions` imports earlier Django admin
  history into the audit trail.
- Read-only API: `GET /api/audit-logs/` with filters `action`, `outcome`,
  `actor_type`, `target_type`, `source_channel`, `actor`, `date_from`,
  `date_to`, `search`, and pagination. Administrator/staff only. Date filters
  include the whole selected day (local server timezone), and search matches
  actor/username, action, outcome, target, reason, device id, IP and source
  channel.
- **Real-time updates:** new audit rows broadcast over the admin-only
  `ws(s)://<backend>/ws/audit/?token=...` WebSocket (`audit_event` message,
  non-staff users rejected with `4403`). The Audit trail page listens live,
  shows a Live pill, also refreshes silently every 20 s as a fallback, and
  keeps all active filters/pagination applied.
- New dashboard **Audit trail** page (Administration section) with filters,
  expandable rows and old → new value panels. Audit rows are immutable; Django
  admin also blocks add/change/delete.

### 3. Dashboard “Fingerprint slots taken” card

- `GET /api/dashboard/stats/` now returns `slots`:
  `total`, `occupied`, `available`, `reserved`, `percent_used`,
  `last_updated`, `recent` and the complete `occupied_slots` list (registry
  rows combined with legacy `Member.hardware_slot` entries).
- The dashboard shows a prominent glowing card with the large `occupied / 127`
  count, percentage progress bar, Taken / Available / Reserved metrics and the
  full list of taken slots. It refreshes automatically after live events.
- Administrators see a **Delete** action on every taken slot (assigned,
  unassigned/orphaned or legacy). A confirmation dialog warns that the physical
  AS608 template and database records will be erased, deletes the slot from the
  system immediately, queues sensor cleanup (`DELETE_SLOT`), refreshes the
  dashboard right away and shows live cleanup status until the device confirms
  completion or the cleanup fails/expires.
- Dashboard charts are interactive and use the system palette: the 7-day
  traffic chart has series toggles, stacked/separate modes, totals, busiest-day
  and unknown-alert insights; Today’s mix includes granted/denied summaries and
  an interactive legend; Hourly activity highlights the peak/current hour and
  lets you click a bar to inspect that hour.

### 4. Big live confirmation cards

- Live WebSocket events appear immediately at the **top of the dashboard** as a
  single large animating payment-confirmation-style card, above the stats and
  the “Fingerprint slots taken” card: green circle with thick check for
  **ACCESS GRANTED**, blue circle with check for **VISITOR ENTERED**, red
  circle with an **X** for **INTRUDER DETECTED**, and amber for
  **FINGERPRINT ENROLLED**.
- The top section shows the large circle, confirmation eyebrow, bold success
  headline and explanatory subtitle. Below it, inside the same card, a tinted
  profile panel shows the person's photo (or initials/unknown placeholder),
  role badge, name, username, phone, email, sensor slot, device location and
  detection time.
- The card pops in with spring/halo animations and is **always visible at the
  top of the dashboard**: on page load it shows the latest recorded event, and
  every new live WebSocket event immediately replaces it with the newest
  detection. It stays on screen until a newer event arrives or the user closes
  it, uses `role="alert"` and respects `prefers-reduced-motion`.

### 5. Professional Reports page

- New endpoint: `GET /api/logs/report-summary/` returns generated timestamp,
  timezone, total, status breakdown, device breakdown, live/buffered counts,
  date range, slot occupancy and applied filters.
- Reports page now includes summary cards, metadata header, filters (dates,
  activity type, device, search), quick date presets, removable active-filter
  chips, a colour-coded activity-mix breakdown, device and live/buffered sync
  insights, a live preview table of the latest matching events, a “what every
  report field means” guide, status legend and upgraded export cards.
- CSV export now includes: Timestamp (local + timezone), Timestamp (UTC),
  Status, Access result/description, Person, Username, Role, Phone, Email,
  Device, Device ID, Hardware slot, Source and Notification status.
- PDF export now includes: a branded indigo header band, generated time,
  timezone, applied filter summary, colour-coded summary cards, activity-mix
  strip and status legend cards, detailed event table with status colour accents
  (timestamp, status, person/username, role, contact, device, source, slot,
  description), continuation headers, truncation notice at 3,000 rows and
  page-numbered footer.
- Exports remain administrator-only and always match the selected filters.

## Production deployment

### Backend

1. Set `DJANGO_DEBUG=False` and a strong, unique `DJANGO_SECRET_KEY`.
2. Set `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS` and
   `CSRF_TRUSTED_ORIGINS` to your real domains.
3. Set `DJANGO_SECURE_SSL_REDIRECT=True` and `DJANGO_SECURE_COOKIES=True`
   behind HTTPS.
4. Configure **Redis** for the channel layer so multiple Daphne workers share
   broadcasts:
   ```
   REDIS_URL=redis://127.0.0.1:6379/0
   ```
   Install and run `redis-server`; `channels-redis` is already in
   `requirements.txt`.
5. Run Daphne (or Uvicorn) behind Nginx:
   ```bash
   daphne -b 0.0.0.0 -p 8000 config.asgi:application
   ```
6. Serve `/static/` and `/media/` through Nginx (or WhiteNoise for static).
7. Use real SMTP credentials and verify SPF/DKIM for deliverability.
8. Back up PostgreSQL and **back up `TEMPLATE_ENCRYPTION_KEY`** — losing it makes
   every stored template unreadable.
9. Restrict `X-Device-API-Key` distribution and rotate it if a terminal is
   compromised.
10. Use `wss://` for the dashboard socket and serve the SPA over HTTPS.

### Frontend

```powershell
cd frontend
npm.cmd run build
```

Deploy `frontend/dist/` behind the same origin (recommended) or a CDN. If the
API lives on another origin, set `VITE_API_BASE_URL` and `VITE_WS_URL` at build
time and add that origin to the backend CORS/CSRF settings.

### Reverse proxy sketch (Nginx)

```nginx
location /api/   { proxy_pass http://127.0.0.1:8000; }
location /media/ { proxy_pass http://127.0.0.1:8000; }
location /ws/ {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
}
location / { root /var/www/fingerprint/dist; try_files $uri /index.html; }
```

---

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `ImproperlyConfigured: DEVICE_API_KEY must be set` | Missing `.env` value. Generate one and restart. |
| `connection to server at "localhost" ... failed` | PostgreSQL not running or wrong `DB_*` values. |
| Login takes several seconds | Password hasher fell back to PBKDF2. Ensure `argon2-cffi` is installed; Argon2 hashes upgrade on next login. |
| Live feed stays "connecting" | Backend must run through ASGI (`runserver` with daphne). Check `/ws/dashboard/?token=...` in devtools. |
| `npm.ps1 cannot be loaded` | Use `npm.cmd`. |
| Email printed to console instead of sent | `EMAIL_BACKEND` is still the console backend; switch to SMTP. |
| Photos 404 in the dashboard | Make sure `/media` is proxied (dev) or served by Nginx (prod). |
| WebSocket closes with code `4401` | Missing/expired JWT in the `?token=` query string; sign in again. |
| Device gets `401` | Wrong or missing `X-Device-API-Key`. |
| Device gets `400 Unknown device_id` | Register it with `python manage.py create_device ...`. |
| Devices page **Enroll fingerprint** button does nothing | Flash the updated firmware; older firmware does not poll `/api/device/commands/`. Ensure the device is online and the command has not expired (3 minutes). |

---

## Further documentation

See **[DOCUMENTATION.md](./DOCUMENTATION.md)** for:

- the complete step-by-step build (Step 1 → Step 9),
- data model and constraint details,
- every endpoint with request/response examples,
- the exact WebSocket contract,
- email template behaviour,
- frontend component structure,
- the security model and validation rules.
