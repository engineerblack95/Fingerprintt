# Technical Documentation

This document explains how the Fingerprint Access Control system was built,
how it works, and how to operate it. It follows the nine build steps from the
original specification, then provides a full technical reference.

---

## Contents

1. [System overview](#1-system-overview)
2. [Edge-matching architecture](#2-edge-matching-architecture)
3. [Build log: Step 1 → Step 9](#3-build-log-step-1--step-9)
4. [Data model](#4-data-model)
5. [API reference](#5-api-reference)
6. [WebSocket contract](#6-websocket-contract)
7. [Email notifications](#7-email-notifications)
8. [Frontend architecture](#8-frontend-architecture)
9. [Security model](#9-security-model)
10. [Management commands](#10-management-commands)
11. [Configuration reference](#11-configuration-reference)
12. [Verification checklist](#12-verification-checklist)
13. [Troubleshooting](#13-troubleshooting)
14. [Production checklist](#14-production-checklist)
15. [Slot registry, audit trail, confirmation popups and reports](#15-slot-registry-audit-trail-confirmation-popups-and-reports)

---

## 1. System overview

The system answers one question: **who passed through a door, and when?**

A fingerprint terminal does the biometric work locally. It holds a copy of the
registered templates, matches a scan against them, and sends only the outcome to
this server. The server is the master source of truth for people, templates and
history; it never performs matching and never sees a fingerprint image.

### Components

| Layer | Technology | Responsibility |
| --- | --- | --- |
| API | Django 6.1 + DRF 3.18 | Validation, persistence, permissions |
| Database | PostgreSQL 17 | Members, devices, encrypted templates, logs |
| Real time | Django Channels 4 + Daphne | Broadcast `entry_event` frames |
| Auth | SimpleJWT | Dashboard access/refresh tokens |
| Device auth | Shared API key | `X-Device-API-Key` header |
| Email | Django SMTP backend | Three HTML alert templates |
| UI | React 19 + Vite 6 | Live dashboard, CRUD, history, devices |
| Charts | Recharts | Trend, hourly traffic, status donut |

### Identity categories

| Status | UI colour | Personal data shown | Email subject |
| --- | --- | --- | --- |
| `MEMBER` | Green | Photo, name, phone, email | `✅ Entry Granted: {name} at {location}` |
| `VISITOR` | Blue | Photo, name, phone, email | `🔵 Visitor Arrived: {name} at {location}` |
| `UNKNOWN` | Red | **None** — location and time only | `🚨 SECURITY ALERT: Unknown person at {location}` |

The red category is deliberately privacy-preserving: an unknown person has no
profile, so no name, contact details or image can be shown or emailed.

---

## 2. Edge-matching architecture

```
Device boot
  └─ GET /api/device/templates/sync/?device_id=FP-FRONT-01
       └─ decrypt templates in memory → base64 → device stores locally
       └─ server marks templates SYNCED

Person scans finger
  └─ device matches locally against its AS608 slot store
       ├─ slot match    → status=MEMBER (generic), hardware_slot=<slot>
       └─ no match      → status=UNKNOWN, member_id=null
  └─ POST /api/device/event/
       └─ validate key, device, timestamp
       └─ resolve hardware_slot → Member.hardware_slot (or legacy Member pk)
            ├─ active MEMBER  → status=MEMBER,  LCD "MEMBER ACCESS"
            ├─ active VISITOR → status=VISITOR, LCD "VISITOR ACCESS"
            └─ no person      → status=UNKNOWN, LCD "UNKNOWN PERSON"
       └─ INSERT EntryLog
       └─ mark device online
       └─ on_commit: WebSocket broadcast + owner email

Admin triggers remote enrollment (large button on Devices page, or physical GPIO button)
  └─ POST /api/devices/{id}/enroll/        (admin JWT, optional member_id)
       └─ selected person is stored on the command for slot assignment
  └─ device idle loop polls POST /api/device/commands/ on LOCAL and RENDER every ~3s
       └─ server marks command DELIVERED (claimed once)
       └─ LCD: "Remote enroll" / "Place finger"
       └─ firmware rejects a finger already stored in any AS608 slot
       └─ firmware runs the same two-step AS608 enrollment as the push button
       └─ on success: POST /api/device/event/ status=ENROLLED slot=N
            └─ event posted to BOTH local server and Render when reachable
       └─ POST /api/device/commands/result/ on the issuing server (COMPLETED/FAILED)
       └─ dashboard polls device status and shows progress/result

Admin deletes a taken slot from the dashboard slot card (assigned, orphaned or legacy)
  └─ POST /api/fingerprint-slots/{slot}/delete/   (admin/staff JWT, optional device_id)
       ├─ immediately clears FingerprintSlot, Member.hardware_slot and encrypted
       │  FingerprintTemplate copies and audits SLOT_DELETE (plus SLOT_DELETE_QUEUE)
       └─ queues DeviceCommand(command=DELETE_SLOT, target_slot={slot})
  └─ device idle loop polls POST /api/device/commands/ and claims the command
       └─ firmware erases the AS608 model with finger.deleteModel(slot)
       └─ reports SUCCESS / failure via POST /api/device/commands/result/
       └─ result marks the cleanup command COMPLETED or FAILED; the slot was
          already removed from the dashboard and database immediately.
```

**Why edge matching?**

- **Latency:** a local match is immediate; no round trip per scan.
- **Privacy:** raw prints and images never leave the terminal.
- **Resilience:** the door still works if the network is down. Events are
  buffered and replayed later; anything older than two minutes is stored with
  `synced_from_device = true`.

**Server-side responsibilities**

- Own the canonical member list and encrypted template archive.
- Serve template deltas to devices (`?since=`).
- Enforce role/status consistency and reject invalid events.
- Record an immutable access history and drive alerts.
- Never match fingerprints.

---

## 3. Build log: Step 1 → Step 9

### Step 1 — Backend scaffold, PostgreSQL, models, migrations

**Created**

```
backend/
├── manage.py
├── requirements.txt
├── .env / .env.example
├── config/{settings,urls,asgi,wsgi,pagination,exceptions}.py
├── accounts/      # custom User + app config
├── members/       # Member, FingerprintTemplate, crypto.py
├── devices/       # Device
├── logs/          # EntryLog
└── notifications/ # app shell + template folder
```

**Key decisions**

- `AUTH_USER_MODEL = "accounts.User"` — a custom user with a unique email,
  separate from the `Member` domain model. Owners log into the dashboard;
  members are people who walk through the door.
- **PostgreSQL only.** `DATABASES` hard-codes the PostgreSQL engine; there is no
  SQLite fallback.
- Every deployment secret is read from `backend/.env` via `python-dotenv`.
  Missing `DEVICE_API_KEY` or `TEMPLATE_ENCRYPTION_KEY` raises
  `ImproperlyConfigured` at startup.
- Fingerprint templates are encrypted with **Fernet** before they reach the
  database (`members/crypto.py`). The key is cached with `lru_cache`.
- `Member.photo` uploads to `media/members/<username>/<uuid>.<ext>` so file names
  cannot collide or leak personal data.
- `EntryLog` has a database `CheckConstraint`:
  `MEMBER`/`VISITOR` ⇒ member is not null; `UNKNOWN` ⇒ member is null.
- Indexes cover the query patterns: status + timestamp, device + timestamp,
  member + timestamp, sync status, online status.

**Verified**

```powershell
python manage.py check
python manage.py makemigrations
python manage.py migrate
```

Result: all five apps migrated into `fingerprint_db`.

---

### Step 2 — JWT auth, serializers, member CRUD

**Created**

- `accounts/serializers.py`, `views.py`, `urls.py`
- `members/serializers.py`, `views.py`, `urls.py`

**Auth endpoints**

- `POST /api/auth/login/` → access + refresh + owner profile.
- `POST /api/auth/refresh/` → rotated access token.
- `GET /api/auth/me/` → current owner profile.

JWT settings: access 60 minutes, refresh 7 days, rotation enabled, Argon2id
password hashing first.

**Member API**

- `MemberViewSet` supports list, retrieve, create, update, partial update and
  delete.
- Multipart parsing is enabled for photo uploads.
- Write and read serializers are separated: `MemberWriteSerializer` validates
  input; `MemberSerializer` returns nested fingerprint summaries and absolute
  `photo_url`.
- `is_active` defaults to `true` for multipart requests (HTML forms omit
  unchecked booleans, which DRF would otherwise read as `false`).
- `POST /api/members/{id}/enroll/` accepts optional base64 `template_data`,
  encrypts it, stores it as `PENDING`, or queues existing templates for sync.
- `GET /api/members/{id}/fingerprints/` returns counts only — never bytes.

**Validation rules**

| Field | Rule |
| --- | --- |
| `username` | ≥ 3 chars; letters, digits, `.`, `_`, `-`; case-insensitive unique |
| `full_name` | ≥ 2 chars; whitespace collapsed; control characters rejected |
| `phone_number` | 7–32 chars from digits, `+`, space, `(`, `)`, `-` |
| `email` | validated, lower-cased |
| `photo` | required; JPEG/PNG/WEBP; Pillow-verified; ≤ 5 MB |
| `role` | `MEMBER` or `VISITOR` |

**Verified**

Login, `/me`, member create with photo, update, delete, duplicate username
rejection, invalid image rejection, and enroll.

---

### Step 3 — Device endpoints and EntryLog creation

**Created**

- `devices/authentication.py` — `DeviceAPIKeyAuthentication`,
  `DevicePrincipal`, `IsDeviceAuthenticated`.
- `devices/serializers.py` — event, heartbeat, template-sync validation.
- `devices/views.py` — three device views + read-only device list.
- `devices/device_urls.py` — mounted under `/api/device/`.
- `logs/services.py` — `record_entry()`.
- `devices/management/commands/create_device.py`
- `devices/management/commands/mark_devices_offline.py`

**Device authentication**

The terminal sends `X-Device-API-Key`. The key is compared with
`secrets.compare_digest` to avoid timing leaks. Devices are not Django users;
`DevicePrincipal` satisfies DRF's permission layer.

**Event validation**

1. API key must be valid.
2. `device_id` must exist.
3. `UNKNOWN` must have `member_id = null`.
4. The firmware's generic `MEMBER` event plus `hardware_slot` is resolved to an
   existing, **active** member; their role becomes the recorded status. Explicit
   `MEMBER`/`VISITOR` events without a slot still require a matching role.
   Unassigned slots are recorded as `UNKNOWN`.
5. Timestamp may not be more than 5 minutes in the future.
6. Events older than 2 minutes are automatically flagged as buffered syncs.

**Write path**

```python
with transaction.atomic():
    log = EntryLog.objects.create(...)
    Device.objects.filter(pk=device.pk).update(is_online=True, last_seen_at=now)

transaction.on_commit(lambda: _dispatch(log.pk))
```

`_dispatch` broadcasts the WebSocket frame and sends the email inside separate
`try/except` blocks. A failed email or dead channel layer can never roll back
the access record.

**Template sync**

- Only active members' templates are returned.
- Optional `since` returns deltas by `updated_at`.
- Templates are decrypted in memory, base64-encoded and returned; failures are
  counted and logged, never exposed.
- Returned templates are marked `SYNCED` with `last_synced_at`.
- The device is marked online.

**Verified**

Heartbeat, MEMBER event, UNKNOWN event, template sync, wrong API key (401),
unknown device (400), mismatched role (400), future timestamp (400).

---

### Step 4 — Django Channels and the WebSocket feed

**Created**

- `config/asgi.py` — `ProtocolTypeRouter` for HTTP + WebSocket.
- `logs/consumers.py` — `DashboardConsumer`.
- `logs/middleware.py` — `JWTAuthMiddleware`.
- `logs/routing.py` — `ws/dashboard/`.
- `logs/realtime.py` — payload builder + group broadcast.

**Connection flow**

1. Browser opens `ws://host/ws/dashboard/?token=<access-token>`.
2. `AllowedHostsOriginValidator` rejects foreign origins.
3. `JWTAuthMiddleware` validates the access token and loads the active user.
4. `DashboardConsumer.connect` rejects anonymous users with close code `4401`.
5. The socket joins the `dashboard` group and receives
   `connection_established`.
6. Application-level `{"type": "ping"}` frames are answered with `pong`.

**Channel layer**

- Development default: `InMemoryChannelLayer` (single process).
- Set `REDIS_URL` to use `channels_redis` for multi-worker deployments.

**Verified**

Two browser sessions received live green/blue/red cards without refresh;
invalid tokens were rejected with 4401.

---

### Step 5 — HTML email notifications

**Created**

- `notifications/emails.py`
- `notifications/templates/notifications/email_member.html`
- `notifications/templates/notifications/email_visitor.html`
- `notifications/templates/notifications/email_unknown.html`
- `notifications/management/commands/send_test_email.py`

**Behaviour**

- Every `EntryLog` dispatches exactly one email to `OWNER_EMAIL`.
- The profile photo is attached inline with `Content-ID: <entry-photo>` so it
  renders in mail clients. If the photo is missing, the template falls back to
  initials.
- Unknown events contain **no** member data and link to
  `FRONTEND_URL/dashboard`.
- Each message has a plain-text alternative for clients that block HTML.
- The console backend is the development default; SMTP is a `.env` change.

**Verified**

`python manage.py send_test_email` and real MEMBER/VISITOR/UNKNOWN events
produced the expected subjects and bodies in the console.

---

### Step 6 — React scaffold, authentication, API client

**Created**

```
frontend/
├── index.html
├── vite.config.js
├── .env / .env.example
└── src/
    ├── main.jsx
    ├── App.jsx
    ├── api/client.js
    ├── context/AuthContext.jsx
    ├── context/ToastContext.jsx
    ├── components/ProtectedRoute.jsx
    └── pages/LoginPage.jsx
```

**API client**

- Axios instance with `baseURL = VITE_API_BASE_URL`.
- Request interceptor attaches `Authorization: Bearer <access>`.
- Response interceptor transparently refreshes an expired access token once,
  queues concurrent failures, and signs the user out if refresh fails.
- Tokens live in `localStorage` under versioned keys.

**Routing**

- `/login` is public.
- `/dashboard`, `/members`, `/logs`, `/devices` are wrapped in
  `ProtectedRoute` + `Layout`.
- Unknown URLs render a styled 404.

**Verified**

Login redirect, refresh-on-401, logout, protected route redirect.

---

### Step 7 — Dashboard live feed, WebSocket hook, charts

**Created**

- `hooks/useDashboardSocket.js`
- `components/LiveFeed.jsx`, `EventCard.jsx`, `StatCard.jsx`
- `components/TrafficChart.jsx`, `HourlyChart.jsx`, `StatusDonut.jsx`
- `pages/DashboardPage.jsx`

**Live feed**

- Subscribes with the access token in the query string.
- Exponential backoff (1 s → 15 s) with keepalive pings every 25 s.
- New events prepend instantly; the list is capped to avoid unbounded memory.
- Card colours and content follow the status contract:
  - green/blue: photo (or initials), name, phone, email, location, time;
  - red: `UNKNOWN PERSON DETECTED`, location, time only.
- A connection badge shows connecting / connected / reconnecting.

**Charts**

- 7-day stacked area/bar trend (members, visitors, unknowns).
- Hourly traffic for today.
- Today's status distribution donut.
- Stat cards: total today, members, visitors, unknowns, plus device health.

**Verified**

A posted UNKNOWN event appeared as a red card in an already-open dashboard
without a refresh; counters updated.

---

### Step 8 — Members, Logs and Devices pages

**Members**

- Responsive card/table listing with search, role filter and active filter.
- Create/edit modal with photo preview, client-side size check and server-side
  validation errors mapped back to fields.
- Delete confirmation dialog.
- Enroll action queues templates for device sync and reports the result.

**Logs**

- Server-side pagination (20/page, up to 100).
- Filters: status (including multi-select), date-from, date-to, device, search.
- Debounced search and request-sequence guards so stale responses cannot
  overwrite newer filter results.
- Status badges, member thumbnails, location and sync indicator.

**Devices**

- Device cards with online/offline state, location, last seen and a search box.
- Administrators can press **Enroll fingerprint** on a device card to trigger the
  same two-step sensor enrollment as the physical button; the card shows queued,
  in-progress, completed (sensor slot) or failed state. Regular accounts remain
  read-only.
- Online state is computed server-side from `last_seen_at` and
  `DEVICE_OFFLINE_AFTER_SECONDS`.

**Verified**

CRUD round trip with photo upload, delete cascade, log filtering, pagination,
and device search.

---

### Step 9 — Polish, error handling, documentation

- Added `preview.proxy` to `vite.config.js` so `npm run preview` behaves like
  the dev server.
- Split `recharts` and React into separate build chunks.
- Added a root `.gitignore` covering secrets, media, caches and build output.
- Wrote `README.md` and this `DOCUMENTATION.md`.
- Ran final checks: `manage.py check`, migration drift check, production build.
- Reviewed accessibility states: focus styles, labels, empty/loading/error
  states, reduced-motion support, responsive breakpoints.

---

## 4. Data model

### `accounts.User`

Extends `AbstractUser`; `email` is unique; `REQUIRED_FIELDS = ["email"]`.
Used only for dashboard/admin login. Passwords are hashed with Argon2id.

### `members.Member`

| Field | Type | Notes |
| --- | --- | --- |
| `id` | BigAutoField | PK |
| `username` | CharField(64) | unique, validated |
| `full_name` | CharField(150) | |
| `phone_number` | CharField(32) | |
| `email` | EmailField | not unique (households share addresses) |
| `role` | CharField(10) | `MEMBER` \| `VISITOR` |
| `hardware_slot` | PositiveSmallIntegerField | unique, 1-127; AS608 slot holding this person's fingerprint |
| `photo` | ImageField | upload path `members/<username>/<uuid>.<ext>` |
| `is_active` | BooleanField | default `True` |
| `created_at` / `updated_at` | DateTimeField | automatic |

Indexes: `(role, is_active)`, `email`, `full_name`, `hardware_slot`.
Ordering: newest first.

### `members.FingerprintSlot`

Authoritative database registry of AS608 sensor slot occupancy (1–127). It is
kept in sync with `Member.hardware_slot` and device enrollment events.

| Field | Type | Notes |
| --- | --- | --- |
| `slot_number` | PositiveSmallIntegerField | PK, 1–127 |
| `status` | CharField(10) | `OCCUPIED` \| `RESERVED` |
| `member` | OneToOneField → Member | nullable; `SET_NULL`; one slot per person |
| `device` | FK → Device | nullable; device that reported the enrollment |
| `command` | FK → DeviceCommand | nullable; remote command that reserved/claimed it |
| `source` | CharField(20) | `PHYSICAL_BUTTON`, `REMOTE_DASHBOARD`, `MANUAL_ASSIGNMENT`, `HISTORICAL_IMPORT`, `API` |
| `enrolled_at` / `updated_at` | DateTimeField | enrollment/update time |

Migration `members.0004_backfill_fingerprint_slots` backfills existing
`Member.hardware_slot` values and historical `ENROLLED` event slots. Deleting a
member releases their registry row.

### `members.FingerprintTemplate`

| Field | Type | Notes |
| --- | --- | --- |
| `id` | BigAutoField | PK |
| `member` | FK → Member | `CASCADE`, related name `fingerprints` |
| `template_data` | BinaryField | **Fernet ciphertext**, never an image |
| `sync_status` | CharField(10) | `PENDING` \| `SYNCED` |
| `last_synced_at` | DateTimeField | nullable |
| `created_at` / `updated_at` | DateTimeField | automatic |

Indexes: `(member, sync_status)`, `sync_status`.
A member may have several templates (multiple fingers).

### `devices.Device`

| Field | Type | Notes |
| --- | --- | --- |
| `id` | BigAutoField | PK |
| `device_id` | CharField(100) | unique hardware identifier |
| `location_name` | CharField(150) | e.g. "Front Door" |
| `is_online` | BooleanField | last known state |
| `last_seen_at` | DateTimeField | updated by events/sync/heartbeat |
| `created_at` / `updated_at` | DateTimeField | automatic |

Indexes: `is_online`, `last_seen_at`. Ordering: location, then device id.

### `devices.DeviceCommand`

| Field | Type | Notes |
| --- | --- | --- |
| `id` | BigAutoField | PK |
| `device` | FK → Device | `CASCADE`, related name `commands` |
| `command` | CharField(20) | `ENROLL` \| `DELETE_SLOT` |
| `status` | CharField(10) | `PENDING` \| `DELIVERED` (shown as “In progress”) \| `COMPLETED` \| `FAILED` \| `EXPIRED` |
| `requested_by` | FK → User | nullable admin who queued it |
| `member` | FK → Member | nullable person selected for slot assignment |
| `target_slot` | PositiveSmallIntegerField | nullable, explicit slot reserved before enrollment or targeted for remote deletion |
| `hardware_slot` | PositiveSmallIntegerField | nullable, reported sensor slot |
| `detail` | CharField(255) | device/result message |
| `created_at` / `delivered_at` / `completed_at` / `expires_at` | DateTimeField | command lifecycle |

`expires_at` defaults to now + `DEVICE_COMMAND_TTL_SECONDS` (180 seconds) so
Django admin, shell and import paths can never create a command with a null
deadline. On the admin add form the deadline is editable; afterwards it is
read-only as part of the audit trail.

Indexes: `(device, status)`, `expires_at`.

### `logs.EntryLog`

| Field | Type | Notes |
| --- | --- | --- |
| `id` | BigAutoField | PK |
| `member` | FK → Member | `SET_NULL`, nullable = UNKNOWN/ENROLLED |
| `member_name` / `member_username` / `member_role` | CharField | durable snapshot of the person at event time |
| `device` | FK → Device | `PROTECT` (history cannot lose its origin) |
| `status` | CharField(10) | `MEMBER` \| `VISITOR` \| `UNKNOWN` \| `ENROLLED` |
| `hardware_slot` | PositiveSmallIntegerField | nullable; AS608 slot matched/enrolled |
| `timestamp` | DateTimeField | indexed, defaults to now |
| `synced_from_device` | BooleanField | true for buffered/replayed events |
| `notification_sent_at` | DateTimeField | nullable; owner alert delivery time |
| `created_at` | DateTimeField | server receipt time |

Indexes: `(status, timestamp)`, `(device, timestamp)`,
`(member, timestamp)`.
Constraint `entrylog_member_matches_status` keeps status and member consistent.

### `audit.AuditLog`

Immutable compliance record (`backend/audit/models.py`). Rows can only be
created through `audit.services.record_audit()`, which never raises into the
business flow.

| Field | Type | Notes |
| --- | --- | --- |
| `timestamp` | DateTimeField | indexed, UTC; serialized with timezone offset |
| `actor_type` | CharField(10) | `USER` \| `DEVICE` \| `SYSTEM` |
| `actor_user` | FK → User | nullable (`SET_NULL`); never a `DevicePrincipal` |
| `actor_label` | CharField(150) | username, device id or system label snapshot |
| `action` | CharField(32) | `CREATE`, `UPDATE`, `DELETE`, `LOGIN`, `LOGIN_FAILED`, `REGISTER`, `PASSWORD_RESET`, `GRANT`, `DENY`, `ENROLL_QUEUE`, `ENROLL_START`, `ENROLL_SUCCESS`, `ENROLL_FAIL`, `SLOT_TAKE`, `SLOT_RELEASE`, `SLOT_CONFLICT`, `SLOT_DELETE_QUEUE`, `SLOT_DELETE`, `COMMAND_CLAIM`, `COMMAND_RESULT`, `SETTING_CHANGE` |
| `target_type` | CharField(24) | `MEMBER`, `FINGERPRINT_SLOT`, `DEVICE`, `COMMAND`, `SETTING`, `AUTH`, `SYSTEM` |
| `target_id` / `target_label` | CharField | target identifier/label snapshot |
| `outcome` | CharField(12) | `SUCCESS` \| `FAILURE` \| `DENIED` \| `ERROR` |
| `source_ip` | CharField(64) | best-effort client IP (proxy-aware) |
| `source_device_id` | CharField(100) | device id for device API actions |
| `source_channel` | CharField(20) | `WEB_DASHBOARD`, `DEVICE_API`, `DJANGO_ADMIN`, `SYSTEM`, `API` |
| `old_value` / `new_value` | JSONField | nullable before/after snapshots |
| `reason` | CharField(500) | human-readable context |
| `metadata` | JSONField | nullable extra structured context |

Indexes: `(action, outcome)`, `(actor_type, timestamp)`,
`(target_type, target_id)`, `(source_channel, timestamp)`. Django admin exposes
the log read-only with add/change/delete disabled.

### Entity relationships

```
User (owner) ──< AuditLog >── Device / System actors
                                    │ 1
Member 1 ── 1 FingerprintSlot       │
   │ 1       n DeviceCommand        │ n
   ├──── n FingerprintTemplate      │
   └──────── n EntryLog ────────────┘
                (member nullable)
```

---

## 5. API reference

### Conventions

- Base URL (development): `http://127.0.0.1:8000`
- Dashboard requests: `Authorization: Bearer <access>`
- Device requests: `X-Device-API-Key: <key>`
- JSON bodies unless noted; member create/update accepts multipart.
- Paginated list responses:

```json
{
  "count": 53,
  "next": "http://127.0.0.1:8000/api/logs/?page=2",
  "previous": null,
  "results": []
}
```

- Validation errors use DRF's shape, normalised by
  `config/exceptions.py`:

```json
{
  "detail": "username: This username is already taken.",
  "errors": { "username": ["This username is already taken."] },
  "status_code": 400
}
```

`detail` is a flat, human-readable summary; `errors` keeps the structured
field-level detail.

### 5.1 Authentication

#### `POST /api/auth/login/`

```json
{ "username": "Engineer", "password": "Landload@100" }
```

```json
{
  "access": "<jwt>",
  "refresh": "<jwt>",
  "user": {
    "id": 1,
    "username": "Engineer",
    "email": "engineerblack95@gmail.com",
    "first_name": "",
    "last_name": "",
    "full_name": "Engineer",
    "is_staff": true,
    "is_superuser": true,
    "last_login": "2026-11-07T09:00:00+02:00"
  }
}
```

Invalid credentials return `401`.

#### `POST /api/auth/refresh/`

```json
{ "refresh": "<jwt>" }
```

Returns a new access token (and a rotated refresh token).

#### `GET /api/auth/me/`

Returns the same `user` object. Requires a bearer token.

### 5.2 Members

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/members/` | Paginated list |
| `POST` | `/api/members/` | Create (multipart) |
| `GET` | `/api/members/{id}/` | Retrieve |
| `PUT` | `/api/members/{id}/` | Full update |
| `PATCH` | `/api/members/{id}/` | Partial update |
| `DELETE` | `/api/members/{id}/` | Delete (cascades templates) |
| `POST` | `/api/members/{id}/enroll/` | Queue/upload template |
| `GET` | `/api/members/{id}/fingerprints/` | Template counts |
| `GET` | `/api/fingerprint-slots/` | Full 1–127 slot map with status/owner |
| `POST` | `/api/fingerprint-slots/{slot}/delete/` | Delete any taken slot from the system immediately and queue physical sensor erasure (admin/staff only) |
| `GET` | `/api/fingerprint-slots/delete-commands/{id}/` | Status of a queued slot-deletion command |

**Remote slot deletion**

`POST /api/fingerprint-slots/{slot}/delete/` is accepted for administrators and
staff. It finds the owning device from the registry, an optional explicit
`device_id` (hardware device ID; numeric database IDs from older clients are
also accepted), the single registered device, or the latest enrollment log; if
multiple devices remain ambiguous it returns `400` asking for `device_id`. The
slot is erased from the system immediately: `delete_slot()` removes the
`FingerprintSlot` row, clears `Member.hardware_slot`, deletes encrypted
`FingerprintTemplate` copies and audits `SLOT_DELETE`. At the same time a
short-lived `DELETE_SLOT` command is queued (audited as `SLOT_DELETE_QUEUE`) so
the terminal erases the physical AS608 model on its next poll. While that
sensor cleanup is active the endpoint returns the existing command, and a
failure or expiry only marks the cleanup command failed/expired — the slot is
already gone from the dashboard/database and its stale sensor template can no
longer grant access. The status endpoint also auto-expires stale commands.
Historical `EntryLog` rows are never deleted.

**Slot uniqueness**

`hardware_slot` is unique across people and the `FingerprintSlot` registry.
Assigning a taken slot returns `400` with an error such as
`Slot 3 is already taken by Alice Two. Choose another free slot or clear that
person's slot first.` Reserved slots return a reserved-slot message. A person
can own only one slot; updates move the registry row and release the old slot.
`GET /api/fingerprint-slots/` returns:

```json
{
  "total": 127,
  "occupied": 1,
  "reserved": 0,
  "available": 126,
  "slots": [
    {
      "slot_number": 1,
      "status": "OCCUPIED",
      "member_id": 6,
      "member_name": "Amina Keza",
      "source": "MANUAL_ASSIGNMENT",
      "enrolled_at": "2026-12-29T08:00:00+02:00"
    }
  ]
}
```

**List filters**

- `?role=MEMBER|VISITOR`
- `?is_active=true|false`
- `?search=` — name, username, email or phone
- `?page=`, `?page_size=` (max 100)

**Create / update fields**

```
username, full_name, phone_number, email, role, hardware_slot, photo, is_active
```

Multipart example:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/members/ `
  -H "Authorization: Bearer $TOKEN" `
  -F "username=jane.doe" `
  -F "full_name=Jane Doe" `
  -F "phone_number=+250 788 000 000" `
  -F "email=jane@example.com" `
  -F "role=MEMBER" `
  -F "is_active=true" `
  -F "photo=@C:\path\jane.jpg"
```

**Member object**

```json
{
  "id": 6,
  "username": "amina.k",
  "full_name": "Amina Keza",
  "phone_number": "+250 788 123 401",
  "email": "amina.keza@example.com",
  "role": "MEMBER",
  "role_display": "Member",
  "hardware_slot": 6,
  "photo": "http://127.0.0.1:8000/media/members/amina.k/abc.png",
  "photo_url": "http://127.0.0.1:8000/media/members/amina.k/abc.png",
  "is_active": true,
  "fingerprint_count": 1,
  "fingerprints": [
    {
      "id": 3,
      "sync_status": "SYNCED",
      "last_synced_at": "2026-11-07T09:29:00+02:00",
      "created_at": "2026-11-01T08:00:00+02:00",
      "updated_at": "2026-11-07T09:29:00+02:00"
    }
  ],
  "created_at": "2026-11-01T08:00:00+02:00",
  "updated_at": "2026-11-07T09:29:00+02:00"
}
```

**Enroll**

```json
{ "template_data": "<base64 template bytes>" }
```

Omit `template_data` to re-queue existing templates. If neither a body nor an
existing template is available the API returns `400`. Response:

```json
{
  "detail": "New fingerprint template stored and queued for device sync.",
  "template_id": 12,
  "member": { "...": "member object" }
}
```

**Fingerprint counts**

```json
{ "count": 2, "pending": 1, "synced": 1 }
```

### 5.3 Logs and statistics

#### `GET /api/logs/`

Read-only, newest first.

| Query | Meaning |
| --- | --- |
| `status` | `MEMBER`, `VISITOR`, `UNKNOWN`, `ENROLLED` or a comma-separated list |
| `date_from` | ISO date or datetime (inclusive) |
| `date_to` | ISO date or datetime (inclusive) |
| `device` | numeric device id |
| `member` | numeric member id |
| `synced` | `true` / `false` |
| `search` | member name/username or location |
| `page`, `page_size` | pagination |

Example:

```
GET /api/logs/?status=UNKNOWN,VISITOR&date_from=2026-11-01&date_to=2026-11-07
```

Log object:

```json
{
  "id": 128,
  "status": "UNKNOWN",
  "member": null,
  "device": { "id": 1, "device_id": "FP-FRONT-01", "location_name": "Front Door" },
  "timestamp": "2026-11-07T09:31:12+02:00",
  "synced_from_device": false,
  "created_at": "2026-11-07T09:31:13+02:00"
}
```

For `MEMBER`/`VISITOR`, `member` is:

```json
{
  "id": 6,
  "username": "amina.k",
  "full_name": "Amina Keza",
  "phone_number": "+250 788 123 401",
  "email": "amina.keza@example.com",
  "role": "MEMBER",
  "photo_url": "http://127.0.0.1:8000/media/members/amina.k/abc.png"
}
```

#### `GET /api/dashboard/stats/`

```json
{
  "date": "2026-11-07",
  "today": { "total": 9, "members": 5, "visitors": 2, "unknowns": 2 },
  "totals": { "members": 3, "visitors": 2, "registered": 5 },
  "devices": { "total": 2, "online": 2 },
  "slots": {
    "total": 127,
    "occupied": 4,
    "reserved": 0,
    "available": 123,
    "percent_used": 3.1,
    "last_updated": "2026-12-29T09:00:00+02:00",
    "recent": [
      {
        "slot_number": 6,
        "status": "OCCUPIED",
        "source": "REMOTE_DASHBOARD",
        "member_id": 6,
        "member_name": "Amina Keza",
        "device_id": "ESP32-01",
        "enrolled_at": "2026-12-29T08:58:00+02:00"
      }
    ]
  },
  "status_distribution": [
    { "status": "MEMBER", "count": 5 },
    { "status": "VISITOR", "count": 2 },
    { "status": "UNKNOWN", "count": 2 }
  ],
  "trend": [
    { "date": "2026-11-01", "members": 6, "visitors": 3, "unknowns": 1, "total": 10 }
  ],
  "hourly": [{ "hour": 0, "count": 0 }, { "hour": 8, "count": 3 }],
  "server_time": "2026-11-07T09:31:13+02:00"
}
```

`trend` always contains seven consecutive days ending today. `hourly` always
contains 24 buckets. Times are localised to `TIME_ZONE`.

#### `GET /api/logs/report-summary/`

Authenticated read-only metadata endpoint used by the Reports page. It accepts
the same filters as `/api/logs/` and returns:

```json
{
  "generated_at": "2026-12-29T09:00:00+02:00",
  "timezone": "Africa/Kigali",
  "total": 53,
  "by_status": [
    { "status": "MEMBER", "label": "Member", "count": 30 },
    { "status": "VISITOR", "label": "Visitor", "count": 10 },
    { "status": "UNKNOWN", "label": "Unknown / Intruder", "count": 8 },
    { "status": "ENROLLED", "label": "Hardware enrolled", "count": 5 }
  ],
  "devices": [
    { "device_id": "ESP32-01", "location_name": "Main Entrance", "count": 53 }
  ],
  "source": { "live": 50, "buffered_sync": 3 },
  "range": {
    "first_event": "2026-12-01T08:00:00+02:00",
    "last_event": "2026-12-29T08:59:00+02:00"
  },
  "slots": { "...": "same slot summary as dashboard stats" },
  "filters": { "status": "UNKNOWN" }
}
```

#### `GET /api/logs/export/?filetype=csv|pdf`

Administrator/staff only; accepts every `/api/logs/` filter and exports exactly
the matching rows.

- **CSV** columns: Timestamp (local), Timestamp (UTC), Status, Access result /
  description, Person, Username, Role, Phone, Email, Device, Device ID,
  Hardware slot, Source, Notification. UTF-8 with BOM for Excel.
- **PDF** (landscape A4): branded title, generated time, server timezone,
  applied filter summary, summary statistics table, status legend, detailed
  event table (timestamp, status, person/username, role, contact, device,
  source, slot, description), page-numbered footer, and truncation notice when
  more than 3,000 rows match (CSV remains complete).

### 5.4 Devices (dashboard)

#### `GET /api/devices/`

Read-only, paginated. Supports `?search=` against location or device id.

```json
{
  "id": 1,
  "device_id": "FP-FRONT-01",
  "location_name": "Front Door",
  "is_online": true,
  "last_seen_at": "2026-11-07T09:31:13+02:00",
  "created_at": "2026-11-01T08:00:00+02:00",
  "updated_at": "2026-11-07T09:31:13+02:00"
}
```

`is_online` is computed from `last_seen_at` and
`DEVICE_OFFLINE_AFTER_SECONDS`; it is not a stale stored flag.

#### `POST /api/devices/{id}/enroll/`

Administrator only (staff/superuser). Queues a short-lived `ENROLL` command for
the terminal and triggers the same two-step sensor enrollment as the physical
button. An optional `member_id` assigns the reported sensor slot to that person
on success, which is what drives role-aware LCD messages on later scans.

An optional explicit target slot can be sent as `slot_number`, `hardware_slot`
or `target_slot` (1–127); leave blank to let the device choose the next free
slot. The target slot is validated against the registry and reserved
(`RESERVED`) for the command until success, failure, expiry or conflict. A
member who already owns a slot, or a slot already taken/reserved, is rejected
with `400` and a clear slot-conflict message before any command is created.

Repeating the call while a command is pending/in progress returns the existing
command (`200`); a new command returns `201`.

```json
{
  "member_id": 6,
  "slot_number": 4,
  "detail": "Remote enrollment armed. The device will start on its next poll - place the finger on the sensor twice. Target sensor slot: 4. Slot will be assigned to Amina Keza.",
  "command": {
    "id": 7,
    "command": "ENROLL",
    "status": "PENDING",
    "target_slot": 4,
    "hardware_slot": null,
    "member_id": 6,
    "member_name": "Amina Keza",
    "detail": "",
    "created_at": "2026-12-18T11:30:00+02:00",
    "delivered_at": null,
    "completed_at": null,
    "expires_at": "2026-12-18T11:33:00+02:00"
  }
}
```

`GET /api/devices/` includes the latest `remote_enrollment` object (or `null`)
so the dashboard can show `PENDING`, `DELIVERED`, `COMPLETED`, `FAILED` or
`EXPIRED`, the target slot and the enrolled sensor slot.

### 5.5 Device-facing API

All three endpoints require `X-Device-API-Key`. Missing or wrong keys return
`401` with `WWW-Authenticate: X-Device-API-Key`.

#### `POST /api/device/event/`

```json
{
  "device_id": "FP-FRONT-01",
  "status": "MEMBER",
  "member_id": 9,
  "hardware_slot": 9,
  "timestamp": "2026-11-07T09:30:00Z",
  "synced_from_device": false
}
```

- `timestamp`, `synced_from_device` and `hardware_slot` are optional.
- The firmware sends generic `MEMBER` plus the matched slot. The server resolves
  the assigned person and records their real `MEMBER`/`VISITOR` status.
- An unmatched/unassigned slot is recorded as `UNKNOWN`.
- The response adds `role`, `role_display`, `lcd_line1` and `lcd_line2` for the
  terminal: `MEMBER ACCESS`, `VISITOR ACCESS` or `UNKNOWN PERSON`.
- `ENROLLED` events report the sensor slot and return `200`. The server claims
  the slot in the registry (`OCCUPIED`, associated with the active delivered
  command/member when present) and records an `ENROLL_SUCCESS` audit row.
- If an `ENROLLED` event reports a slot already owned by another person or
  reserved by a different command, the server returns `409 Conflict` with
  `slot_conflict: true` and a clear `detail` message; no entry log is written.
  The firmware rolls back the sensor template with `deleteModel()` on conflict
  or sync failure.
- Every `GRANT`/`DENY`/slot action writes an immutable `AuditLog` row attributed
  to the device (`actor_type = DEVICE`, `source_device_id = device_id`).
- Returns `201` with the created log object (or `200` for `ENROLLED`).
- Errors: `400` for validation, `401` for auth, `409` for slot conflict,
  `404` for unknown device in the heartbeat/sync endpoints.

#### `POST /api/device/heartbeat/`

```json
{ "device_id": "FP-FRONT-01" }
```

```json
{
  "status": "ok",
  "device_id": "FP-FRONT-01",
  "server_time": "2026-11-07T09:30:00+02:00"
}
```

#### `GET /api/device/templates/sync/?device_id=FP-FRONT-01&since=2026-11-01T00:00:00Z`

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
      "hardware_slot": 6,
      "template_data": "<base64>",
      "updated_at": "2026-11-07T09:29:00+02:00"
    }
  ]
}
```

#### `POST /api/device/commands/`

Called by the idle firmware to claim queued dashboard commands. It also marks
the device online. A command is returned only once (`PENDING` → `DELIVERED`).

```json
{ "device_id": "ESP32-01" }
```

```json
{
  "device_id": "ESP32-01",
  "server_time": "2026-12-18T11:30:03+02:00",
  "commands": [
    {
      "id": 7,
      "command": "ENROLL",
      "target_slot": 4,
      "created_at": "...",
      "expires_at": "..."
    }
  ]
}
```

The poll expires stale commands and releases any expired slot reservation
before claiming the next pending command. `COMMAND_CLAIM` is audited per claim.

#### `POST /api/device/commands/result/`

Reports the outcome of a claimed command. On success `hardware_slot` (1-127) is
required. The server occupies that slot for the selected member and fails the
command with `409 Conflict` (releasing any reservation) if the slot belongs to
another person. A failed enrollment releases the reserved target slot and
records `detail`.

```json
{
  "device_id": "ESP32-01",
  "command_id": 7,
  "success": true,
  "hardware_slot": 4,
  "detail": "Fingerprint stored in sensor slot 4."
}
```

### 5.6 Audit trail

#### `GET /api/audit-logs/`

Administrator/staff only (read-only account receives `403`). Returns paginated
immutable audit rows with display labels (`action_display`, `outcome_display`,
`actor_type_display`, `target_type_display`, `source_channel_display`) and
JSON `old_value` / `new_value` / `metadata`.

| Query | Meaning |
| --- | --- |
| `action` | exact action code, e.g. `GRANT`, `SLOT_CONFLICT`, `LOGIN_FAILED` |
| `outcome` | `SUCCESS`, `FAILURE`, `DENIED`, `ERROR` |
| `actor_type` | `USER`, `DEVICE`, `SYSTEM` |
| `target_type` | `MEMBER`, `FINGERPRINT_SLOT`, `DEVICE`, `COMMAND`, `ENTRY_LOG`, `USER`, `SETTING`, `AUTH`, `SYSTEM` |
| `source_channel` | `WEB_DASHBOARD`, `DEVICE_API`, `DJANGO_ADMIN`, `SYSTEM`, `API` |
| `actor` | matches actor label, username or source device id |
| `date_from` / `date_to` | ISO date or datetime bounds; date-only `date_to` includes the entire day in the server timezone |
| `search` | actor/username, action, outcome, target type/label/id, reason, device id, source IP or source channel |
| `page`, `page_size` | pagination |

Example row:

```json
{
  "id": 42,
  "timestamp": "2026-12-29T09:15:00+02:00",
  "actor_type": "USER",
  "actor_type_display": "User",
  "actor_user": 1,
  "actor_label": "Engineer",
  "action": "SLOT_CONFLICT",
  "action_display": "Slot conflict",
  "target_type": "FINGERPRINT_SLOT",
  "target_type_display": "Fingerprint slot",
  "target_id": "3",
  "target_label": "Slot 3",
  "outcome": "DENIED",
  "outcome_display": "Denied",
  "source_ip": "203.0.113.10",
  "source_device_id": "",
  "source_channel": "WEB_DASHBOARD",
  "source_channel_display": "Web dashboard",
  "old_value": { "slot_number": 3, "owner": "Alice Two" },
  "new_value": { "slot_number": 3, "requested_for": "Bob Two" },
  "reason": "Attempt to assign unavailable slot 3.",
  "metadata": null
}
```

---

## 6. WebSocket contract

**URL:** `ws(s)://<host>/ws/dashboard/?token=<access-token>`

The token is a query parameter because browsers cannot set headers on a
WebSocket handshake. Always use `wss://` in production.

**Origin validation:** `AllowedHostsOriginValidator` only accepts hosts in
`ALLOWED_HOSTS`.

**On connect**

```json
{
  "type": "connection_established",
  "user": { "username": "Engineer" },
  "timestamp": "2026-11-07T09:30:00+02:00"
}
```

**On every entry**

```json
{
  "type": "entry_event",
  "status": "MEMBER",
  "member": {
    "full_name": "Amina Keza",
    "phone_number": "+250 788 123 401",
    "email": "amina.keza@example.com",
    "photo_url": "http://127.0.0.1:8000/media/members/amina.k/abc.png"
  },
  "device": { "location_name": "Front Door" },
  "timestamp": "2026-11-07T09:31:12+02:00"
}
```

For `UNKNOWN`, `member` is `null`. The dashboard renders only
`UNKNOWN PERSON DETECTED`, the location and the time.

**Audit WebSocket:** `ws(s)://<host>/ws/audit/?token=<access-token>` is
available only to staff/superusers (others are closed with `4403`). After a
successful connection it sends `connection_established`; every new audit row is
pushed as a full serialized audit payload with `"type": "audit_event"`.
Application-level `{"type": "ping"}` receives `{"type": "pong"}`.

**Keepalive**

Client → server: `{"type": "ping"}`
Server → client: `{"type": "pong", "timestamp": "..."}`

**Close codes**

| Code | Meaning |
| --- | --- |
| `4401` | Missing, invalid or expired JWT |
| `1000` | Normal close (logout/navigation) |

**Reconnection:** exponential backoff 1 s → 2 s → 4 s → 8 s → 15 s, reset on a
successful open. A 25-second ping keeps proxies from closing idle sockets.

---

## 7. Email notifications

**Recipient:** `OWNER_EMAIL`.
**From:** `DEFAULT_FROM_EMAIL`.
**Transport:** Brevo HTTPS API (`notifications.brevo_api.BrevoAPIEmailBackend`)
whenever `BREVO_API_KEY` is set; the console backend otherwise. The old SMTP
relay remains available (`EMAIL_HOST`, `EMAIL_PORT`, …) if
`EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend` is set explicitly.

| Status | Subject | Template | Contents |
| --- | --- | --- | --- |
| `MEMBER` | `✅ Entry Granted: {name} at {location}` | `email_member.html` | Green header, photo, name, role, phone, email, location, timestamp |
| `VISITOR` | `🔵 Visitor Arrived: {name} at {location}` | `email_visitor.html` | Blue header, photo, name, role, phone, email, location, timestamp |
| `UNKNOWN` | `🚨 SECURITY ALERT: Unknown person at {location}` | `email_unknown.html` | Red header, `UNKNOWN PERSON DETECTED`, `UNKNOWN / INTRUDER`, location, timestamp, "No registered profile found — no image, name, or contact available", dashboard button |

**Implementation notes**

- Messages are `EmailMultiAlternatives` with HTML + plain text.
- Photos are inline CID attachments (`<entry-photo>`); the template falls back
  to initials when there is no photo.
- The dashboard button points to `FRONTEND_URL/dashboard`.
- Sending happens after the DB commit and is wrapped in `try/except`, so email
  failure never loses the log.
- The timestamp is formatted in the local timezone:
  `Friday, 07 November 2026 at 09:31 EAT`.

Test:

```powershell
python manage.py send_test_email            # send a real message
python manage.py send_test_email --check-key  # validate the key, send nothing
```

**Deployment diagnostics.** Startup logs one line with the active backend, the
masked key and its fingerprint (`sha256` prefix), the sender and the public
URLs. Compare that fingerprint with the working local key. Two admin-only
endpoints answer the same question over HTTP:

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/notifications/status/` | Commit, masked key, fingerprint, sender and whether Brevo accepts the key |
| `POST` | `/api/notifications/key/` | Validate and install a replacement Brevo key (stored encrypted, overrides the environment value) |
| `DELETE` | `/api/notifications/key/` | Remove the stored override and fall back to `BREVO_API_KEY` |
| `POST` | `/api/notifications/test/` | Deliver a real test message to `OWNER_EMAIL` |
| `GET` | `/api/health/` | Public liveness probe: deployed commit, email backend/readiness/key fingerprint, remote-enrollment schema readiness |

A `401 {"message":"Key not found"}` from Brevo means the deployed
`BREVO_API_KEY` is invalid, revoked, or was pasted with surrounding quotes or a
trailing newline. The loader strips quotes/BOM/whitespace, but the key itself
must exist in the Brevo account that owns it.

---

## 8. Frontend architecture

### Stack

React 19, Vite 6, React Router 7, Axios, Recharts, lucide-react. Plain
JavaScript (JSX), no TypeScript, no UI framework — the design system lives in
`src/index.css` using CSS custom properties.

### Structure

```
src/
├── main.jsx                 # providers + router
├── App.jsx                  # routes
├── index.css                # design tokens, layout, responsive rules
├── api/client.js            # axios + JWT refresh queue
├── context/
│   ├── AuthContext.jsx      # login/logout/session bootstrap
│   └── ToastContext.jsx     # transient notifications
├── hooks/useDashboardSocket.js
├── utils/{constants,format}.js
├── components/
│   ├── Layout.jsx           # sidebar + topbar + outlet (Audit trail admin link)
│   ├── ProtectedRoute.jsx, AdminRoute.jsx
│   ├── PageHeader.jsx, StatCard.jsx
│   ├── LiveFeed.jsx, EventCard.jsx
│   ├── SlotOccupancyCard.jsx         # dashboard "slots taken" card
│   ├── AccessConfirmationPopup.jsx   # big live confirmation overlay
│   ├── TrafficChart.jsx, HourlyChart.jsx, StatusDonut.jsx
│   ├── MemberCard.jsx, MemberForm.jsx # slot availability/taken feedback
│   ├── Modal.jsx, ConfirmDialog.jsx
│   ├── Pagination.jsx, Loader.jsx, EmptyState.jsx, ErrorBanner.jsx
│   ├── Badges.jsx, ChartTooltip.jsx
│   └── pages: LoginPage.jsx, DashboardPage.jsx, MembersPage.jsx,
│       LogsPage.jsx, DevicesPage.jsx, ReportsPage.jsx,
│       AuditTrailPage.jsx, NotFoundPage.jsx
```

### State and data flow

- `AuthContext` owns tokens and the current owner, and exposes
  `login`, `logout` and `isAuthenticated`.
- Pages fetch through `api/client.js`; the interceptor refreshes once on `401`.
- Search/filter requests carry a monotonically increasing sequence number so a
  slow response from an older filter cannot overwrite newer results.
- Dashboard stats are refetched when a WebSocket event arrives (throttled) and
  the live feed is updated locally.
- The Dashboard places `AccessConfirmationPopup` at the top of the page (above
  the stats grid and `SlotOccupancyCard`). Live events render one large
  white payment-confirmation-style card with a tone-colored top accent, a big
  animated filled circle (green/blue check or red X), eyebrow, bold headline,
  explanatory subtitle, and a tinted profile panel beneath it containing the
  person's photo/initials/placeholder, role badge, name, username, phone,
  email, sensor slot, device and time. It pops in with spring/halo animations
  and stays visible showing the newest detection (seeded from the latest log on
  page load and replaced immediately by each live WebSocket event), with manual
  close, `role="alert"` and reduced-motion fallback.
- The Reports page loads `/api/logs/report-summary/` plus a 10-row preview,
  exposes date/status/device/search filters, summary cards, field definitions,
  and admin-only CSV/PDF export buttons matching the active filters.
- The admin-only Audit trail page (`/audit`, guarded by `AdminRoute`) lists
  `/api/audit-logs/` with filters, expandable rows and old → new JSON panels.
  It connects to `/ws/audit/` for immediate row updates (Live pill) and also
  silently refreshes every 20 s as a fallback. Public read-only accounts are
  redirected away and receive `403` from the API.
- Member form loads `/api/fingerprint-slots/` to show whether a chosen slot is
  free, taken by someone else or reserved, and blocks taken slots client-side
  before the server also rejects them. Devices page shows an optional explicit
  target-slot input with the same feedback plus clear slot-conflict errors.
- All async surfaces have loading, empty and error states.

### Responsive design

- Sidebar collapses to a top bar under 900 px.
- Stat cards and charts reflow to a single column on phones.
- Tables become stacked cards on narrow screens.
- Focus-visible rings, semantic labels, and `prefers-reduced-motion` support.

### Build

```powershell
npm.cmd run build
```

`recharts` and React are split into separate chunks so the login screen loads
quickly and vendor code caches independently.

---

## 9. Security model

### Fingerprint data

- Only **templates**, never images, are accepted or stored.
- Templates are encrypted with Fernet before `INSERT`; the database contains
  ciphertext only.
- Decryption happens in memory during device sync and is never logged or
  returned to the dashboard.
- Losing `TEMPLATE_ENCRYPTION_KEY` makes templates unrecoverable — back it up
  separately from the database.
- The API refuses template payloads larger than 64 KB (base64-decoded).

### Dashboard authentication

- JWT bearer tokens (SimpleJWT).
- Access 60 minutes, refresh 7 days, refresh rotation enabled.
- Argon2id is the preferred password hasher; legacy PBKDF2 hashes upgrade on
  next login.
- WebSocket connections validate the same JWT and require an active user.
- Protected routes redirect unauthenticated visitors to `/login`.

### Device authentication

- Shared `DEVICE_API_KEY` sent as `X-Device-API-Key`.
- Constant-time comparison (`secrets.compare_digest`).
- Devices are not Django users and cannot access dashboard endpoints.
- Dashboard users cannot post device events without the key.
- A device must be registered before it can report events.
- Rotate the key if a terminal is lost or compromised.

### Input validation

- DRF serializers validate every field; model constraints back-stop the
  database.
- Uploads are size-limited, content-type checked and Pillow-verified.
- Usernames, names and phone numbers are sanitised and length-bounded.
- Log filters validate status values and numeric ids; dates must be ISO.
- Event role/status consistency and future-timestamp limits are enforced
  server-side.
- Django's `DATA_UPLOAD_MAX_MEMORY_SIZE` caps request bodies at 6 MB.
- AS608 slot uniqueness is enforced in the `FingerprintSlot` registry and
  `Member.hardware_slot` unique column; all member, device event, command and
  firmware paths reject or roll back a duplicate slot with a clear message.
- A person can own only one occupied slot; re-enrollment of an already
  enrolled member is blocked.

### Audit trail

- `AuditLog` rows are append-only: the API is read-only and Django admin
  disables add/change/delete for every user.
- Audit writes go through `audit.services.record_audit()`, which normalises
  actors (device principals are recorded as `DEVICE`, never as a `User` FK)
  and never raises into the business transaction.
- Django admin changes to entry logs, members, devices, commands, templates and
  user accounts are recorded by `AuditedAdminMixin` (`DJANGO_ADMIN` channel)
  with old → new snapshots; sensitive fields (`password`, `template_data`) are
  excluded. Admin sign-in success/failure is also audited.
- New audit rows are pushed after commit to the admin-only `/ws/audit/` group;
  read-only accounts are rejected with close code `4403`.
- Audit access is administrator/staff only; public read-only accounts receive
  `403` and are redirected away from `/audit` in the dashboard.

### Transport and browser hardening

- `CORS_ALLOWED_ORIGINS` is an explicit allow-list; credentials are disabled.
- `CSRF_TRUSTED_ORIGINS` is explicit.
- `X_FRAME_OPTIONS = DENY`, `nosniff`, `same-origin` referrer policy.
- HTTPS redirect and secure cookies can be enabled with environment flags.
- Secrets live in `.env`, which is git-ignored; `.env.example` documents every
  key without values.

### Side-effect isolation

WebSocket broadcasts and emails run in `transaction.on_commit` inside
`try/except`. A failure in either is logged; the access record is still
committed.

---

## 10. Management commands

| Command | Purpose |
| --- | --- |
| `python manage.py create_owner` | Create/update the owner from `OWNER_*` |
| `python manage.py create_device --device-id ID --location "Name"` | Register or rename a device |
| `python manage.py mark_devices_offline` | Flag devices whose last heartbeat is stale |
| `python manage.py seed_demo [--force]` | Demo devices, members, templates and 7 days of logs |
| `python manage.py send_test_email` | Send a test email to `OWNER_EMAIL` |

`seed_demo` creates gradient avatar photos and **placeholder encrypted
templates** — it never creates fingerprint images.

---

## 11. Configuration reference

All backend configuration lives in `backend/.env`.

| Variable | Default | Description |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | — (required) | Signing key |
| `DJANGO_DEBUG` | `False` | Debug mode |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated hosts |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | Absolute media URLs |
| `FRONTEND_URL` | `http://localhost:5173` | Dashboard links in emails |
| `DB_NAME` | `fingerprint_db` | PostgreSQL database |
| `DB_USER` | `postgres` | PostgreSQL user |
| `DB_PASSWORD` | — (required) | PostgreSQL password |
| `DB_HOST` / `DB_PORT` | `localhost` / `5432` | PostgreSQL address |
| `DB_CONN_MAX_AGE` | `0` | Persistent DB connections (seconds). Keep `0` for local/Daphne or without a connection pooler to avoid PostgreSQL "too many clients already" errors; only raise with PgBouncer or a sized pool |
| `OWNER_USERNAME` | `Engineer` | Bootstrap owner username |
| `OWNER_EMAIL` | — | Owner email and alert recipient |
| `OWNER_PASSWORD` | — | Bootstrap owner password |
| `JWT_ACCESS_MINUTES` | `60` | Access token lifetime |
| `JWT_REFRESH_DAYS` | `7` | Refresh token lifetime |
| `DEVICE_API_KEY` | — (required) | Device shared secret |
| `DEVICE_OFFLINE_AFTER_SECONDS` | `120` | Online threshold |
| `DEVICE_COMMAND_TTL_SECONDS` | `180` | Lifetime of a dashboard enrollment command |
| `TEMPLATE_ENCRYPTION_KEY` | — (required) | Fernet key |
| `MAX_TEMPLATE_BYTES` | `65536` | Template size cap |
| `MAX_PHOTO_BYTES` | `5242880` | Photo size cap |
| `EMAIL_BACKEND` | console | `console` or `smtp` backend |
| `EMAIL_HOST` / `EMAIL_PORT` | `smtp.gmail.com` / `587` | SMTP server |
| `EMAIL_USE_TLS` / `EMAIL_USE_SSL` | `True` / `False` | SMTP security |
| `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | — | SMTP credentials |
| `DEFAULT_FROM_EMAIL` | `Fingerprint Access <...>` | Sender |
| `EMAIL_TIMEOUT` | `15` | SMTP timeout (seconds) |
| `CORS_ALLOWED_ORIGINS` | `http://localhost:5173,...` | Browser allow-list |
| `CSRF_TRUSTED_ORIGINS` | `http://localhost:5173,...` | CSRF allow-list |
| `REDIS_URL` | empty | Enables the Redis channel layer |
| `TIME_ZONE` | `Africa/Kigali` | Local time for stats/emails |
| `DJANGO_SECURE_SSL_REDIRECT` | `False` | Force HTTPS when not debugging |
| `DJANGO_SECURE_COOKIES` | `False` | Secure cookies when not debugging |

Frontend (`frontend/.env`):

| Variable | Default | Description |
| --- | --- | --- |
| `VITE_API_BASE_URL` | `/api` | API prefix |
| `VITE_WS_URL` | empty | Absolute WebSocket URL; empty = same origin |
| `VITE_BACKEND_URL` | `http://localhost:8000` | Used for absolute links |

---

## 12. Verification checklist

Run these after a fresh install.

### Backend

```powershell
cd backend
python manage.py check
python manage.py makemigrations --check --dry-run   # no pending changes
python manage.py migrate
python manage.py create_owner
python manage.py seed_demo --force
python manage.py send_test_email
```

- [ ] `check` reports no issues.
- [ ] No migration drift.
- [ ] Owner can log in at `/admin/`.
- [ ] Test email prints (console) or arrives (SMTP).

### API

- [ ] `POST /api/auth/login/` returns tokens + user.
- [ ] `GET /api/members/` returns paginated results.
- [ ] Create a member with a photo; `photo_url` opens.
- [ ] Duplicate username → `400`.
- [ ] Invalid image → `400`.
- [ ] `POST /api/members/{id}/enroll/` queues a template.
- [ ] `GET /api/logs/?status=UNKNOWN` filters correctly.
- [ ] `GET /api/dashboard/stats/` returns 7 trend days, 24 hours and `slots`.
- [ ] `GET /api/fingerprint-slots/` returns all 127 slots with owner labels.
- [ ] Assigning an occupied slot → `400` with "Slot N is already taken by …".
- [ ] `GET /api/logs/report-summary/` returns metadata, counts and slot summary.
- [ ] CSV/PDF exports require admin and match the active filters.
- [ ] `GET /api/audit-logs/` is admin-only and supports filters/search.
- [ ] Device event with a wrong key → `401`.
- [ ] `UNKNOWN` with a `member_id` → `400`.
- [ ] `ENROLLED` on an occupied slot → `409` with `slot_conflict: true`.
- [ ] Template sync returns base64 templates and marks them `SYNCED`.
- [ ] The database column contains ciphertext, not readable template bytes.

### Real time

- [ ] Dashboard shows `connected`.
- [ ] Posting a MEMBER event adds a green card instantly.
- [ ] Posting a VISITOR event adds a blue card instantly.
- [ ] Posting an UNKNOWN event adds a red card with no personal data.
- [ ] Live events show the large confirmation popup (granted, visitor,
      intruder, enrolled) and auto-dismiss/queue correctly.
- [ ] Dashboard "Fingerprint slots taken" count matches the database registry.
- [ ] Counters and charts update.
- [ ] Invalid/expired token → close code `4401`.

### UI

- [ ] Login redirects to `/dashboard`.
- [ ] Refresh keeps the session; logout clears it.
- [ ] Member create/edit/delete work with photo upload.
- [ ] Logs status and date filters work, including rapid changes.
- [ ] Devices show online/offline and last seen.
- [ ] Both physical button and dashboard Enroll fingerprint work; a taken
      slot shows a clear error and cannot be enrolled.
- [ ] Member form shows free/taken/reserved slot state before saving.
- [ ] Reports page shows metadata, summary cards, preview, field guide and
      working CSV/PDF exports for admins.
- [ ] Audit trail page is visible only to admins and expands old → new values.
- [ ] Layout is usable at 360 px, 768 px and 1440 px.
- [ ] Loading, empty and error states render.
- [ ] `npm.cmd run build` succeeds.

---

## 13. Troubleshooting

| Problem | Diagnosis | Fix |
| --- | --- | --- |
| `ImproperlyConfigured` on startup | Missing secret | Set `DEVICE_API_KEY` / `TEMPLATE_ENCRYPTION_KEY` in `.env` |
| `psycopg` connection refused | PostgreSQL down or wrong port | Start the service; verify `DB_*` |
| `database "fingerprint_db" does not exist` | DB not created | `CREATE DATABASE fingerprint_db;` |
| Login is slow | PBKDF2 fallback | Install `argon2-cffi`; log in again to upgrade the hash |
| `401` on every dashboard call | Expired token / missing header | Sign in again; check the refresh flow |
| WebSocket stuck connecting | WSGI server or wrong proxy | Run Daphne/`runserver`; proxy `/ws` with upgrade headers |
| WebSocket `4401` | Invalid/expired JWT | Re-login; check `VITE_WS_URL` |
| Live feed works but email doesn't | Console backend or SMTP rejected | Check `EMAIL_BACKEND`; use an app password |
| Deployed email fails, local works | `401 {"message":"Key not found"}` — deployed `BREVO_API_KEY` differs or was revoked | Compare fingerprints via logs or `/api/notifications/status/`, paste the working key in the host's environment, redeploy |
| `WSREJECT /ws/dashboard/` in production | Origin not trusted, or the static host cannot proxy WebSockets | The ASGI app trusts `FRONTEND_URL`/`CORS_ALLOWED_ORIGINS`; the frontend connects directly to `wss://<backend>/ws/dashboard/` |
| Password reset mail never arrives | Email transport broken (see above) | Fix the key; the endpoint deliberately returns the same generic response either way |
| `npm.ps1 cannot be loaded` | PowerShell policy | Use `npm.cmd` |
| Photos 404 | `/media` not served | Dev proxy or Nginx `/media/` |
| Admin clicks **Enroll fingerprint** but device never reacts | Firmware is older than the remote-command polling code, device is offline, or command expired | Flash `ESP32_Firmware/ESP32_Firmware.ino`; check device last seen and retry within `DEVICE_COMMAND_TTL_SECONDS` (default 180 s) |
| `Unknown device_id` | Device not registered | `create_device` |
| `status must be VISITOR` | Role/status mismatch | Send the member's actual role |
| Templates fail to decrypt | Key changed | Restore the original `TEMPLATE_ENCRYPTION_KEY` |
| No events across multiple workers | In-memory channel layer | Set `REDIS_URL` |
| `Slot N is already taken by …` | Slot registry says the slot is owned by another person | Choose a free slot, clear the owner's slot, or let the device auto-pick |
| `Slot N is reserved for an active enrollment command` | A remote enrollment is pending/delivered for that slot | Wait for the command to complete/expire (`DEVICE_COMMAND_TTL_SECONDS`) or pick another slot |
| Device shows `Slot taken / Enrollment blocked` | Sensor or server rejected the target slot (409 or occupied on sensor) | Use a free slot; the firmware deleted the unsaved template |
| `no such table: members_fingerprintslot` / `audit_auditlog` / `target_slot` | Pending migrations on the server | Run `python manage.py migrate` and redeploy |
| Audit page empty or `403` | Account is not staff/superuser, or events happened before deploying the audit migration | Sign in as an administrator and run `python manage.py migrate` so `audit.0002`/`audit.0003` apply and existing Django admin history is backfilled |
| Django admin changes do not appear in Audit trail | Backend running old code before the audited-admin mixin, or pending migrations | Pull/deploy the latest backend, run `python manage.py migrate`, restart Django, and keep the Audit trail page open (it updates live via `/ws/audit/` and refreshes silently as fallback) |
| Live confirmation card does not appear | No events exist yet, or the user dismissed it and no newer event has arrived | The card is seeded from the newest log row on load and replaced immediately by live WebSocket events; click Refresh to restore the latest event |
| Audit date filter returns nothing | Was previously excluding the selected \"To date\" day | Fixed: date-only bounds now include the whole day; update/redeploy the backend and use `Reset filters` |
| Reports PDF truncated | More than 3,000 matching rows | Narrow the filters or use CSV for the full history |
| `FATAL: sorry, too many clients already` | PostgreSQL `max_connections` reached, usually from persistent `DB_CONN_MAX_AGE` connections held by idle dev-server/ASGI worker threads or stray processes | Set `DB_CONN_MAX_AGE=0` (now the default), restart the local Django server, and terminate idle sessions (`SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'fingerprint_db' AND pid <> pg_backend_pid();`). Only raise `DB_CONN_MAX_AGE` when using PgBouncer or a sized pool |

---

## 14. Production checklist

- [ ] `DJANGO_DEBUG=False`
- [ ] Strong, unique `DJANGO_SECRET_KEY`
- [ ] Real `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`,
      `CSRF_TRUSTED_ORIGINS`
- [ ] HTTPS with `DJANGO_SECURE_SSL_REDIRECT=True` and
      `DJANGO_SECURE_COOKIES=True`
- [ ] Redis channel layer (`REDIS_URL`) for multiple workers
- [ ] Run `python manage.py migrate` after pulling the slot registry, audit
      trail (`audit.0001`–`audit.0003` including Django admin backfill), and
      device `target_slot` migrations
- [ ] Confirm audit logs are accessible only to administrators (read-only
      accounts redirected from `/audit` and `403` from `/api/audit-logs/`)
- [ ] Confirm firmware includes `target_slot` handling, duplicate-finger guard
      and `deleteModel()` rollback on slot conflict/sync failure
- [ ] Daphne/Uvicorn behind Nginx with WebSocket upgrade headers
- [ ] Static and media served by the reverse proxy or object storage
- [ ] SMTP with SPF/DKIM configured; alerts verified end to end
- [ ] PostgreSQL backups **and** a separate backup of
      `TEMPLATE_ENCRYPTION_KEY`
- [ ] Device API key stored securely on terminals; rotation plan documented
- [ ] Owner password changed from the development default
- [ ] Log retention policy agreed
- [ ] Monitoring for device heartbeats and failed email delivery
- [ ] Frontend built with production API/WS URLs and served over HTTPS

---

## 15. Slot registry, audit trail, confirmation popups and reports

### 15.1 One fingerprint per AS608 slot

- New model `members.FingerprintSlot` (table `members_fingerprintslot`) stores
  each slot's status (`OCCUPIED` / `RESERVED`), owner, device, command, source
  and timestamps. Migration `members.0003_fingerprintslot` creates it and
  `members.0004_backfill_fingerprint_slots` backfills existing
  `Member.hardware_slot` and historical `ENROLLED` log slots.
- Rules enforced by `backend/members/slots.py`:
  - A slot number can belong to at most one person / template.
  - A person can own at most one occupied slot (`Member.hardware_slot` is
    unique and `FingerprintSlot.member` is a unique OneToOne relation).
  - Reserved slots belong to one active remote `DeviceCommand`; claiming or
    reserving them for another command/person raises `SlotConflict`.
  - Expired commands, failed enrollments, deleted members and changed member
    slots release the old registry row.
- Error message contract:
  - Occupied: `Slot {n} is already taken by {owner}. Choose another free slot
    or clear that person's slot first.`
  - Reserved: `Slot {n} is reserved for an active enrollment command. Choose
    another free slot or wait for it to finish.`
  - Member already enrolled: `{name} already has a fingerprint enrolled in slot
    {n}. A person can only own one fingerprint slot.`
- Where enforced:
  - Member create/update serializer and view (`PATCH/PUT /api/members/{id}/`).
  - Remote enrollment (`POST /api/devices/{id}/enroll/`) validates/rejects
    before creating a command and reserves an explicit free `target_slot` in a
    transaction. A taken slot returns `400` and writes a `SLOT_CONFLICT` audit
    row. The command poll returns `target_slot` to the firmware.
  - Device `ENROLLED` events and command results occupy the slot atomically;
    conflicts return `409 Conflict` with `slot_conflict: true`, fail the command
    and release any reservation. During an active remote `ENROLL` command the
    event validates the reported slot and links it to the command without
    occupying it; only the confirmed `DeviceCommandResultView` success owns
    occupancy. Physical-button `ENROLLED` events still occupy immediately.
    Failed, rejected or expired remote enrollments never permanently take a
    slot (expiry releases only `RESERVED` reservations, never `OCCUPIED` rows).
  - Administrators can delete any taken slot (assigned, unassigned/orphaned or
    legacy) via `POST /api/fingerprint-slots/{slot}/delete/`. The backend
    immediately clears the slot registry, member assignment and encrypted
    templates and audits `SLOT_DELETE_QUEUE`/`SLOT_DELETE`; the queued
    `DELETE_SLOT` command asks the firmware to erase the sensor model
    (`deleteModel`/`loadModel`) and records cleanup success/failure. A failed or
    expired cleanup command does not restore the deleted slot, and its leftover
    sensor template resolves to denied/unknown access.
  - Firmware (`ESP32_Firmware/ESP32_Firmware.ino`) still performs duplicate
    finger detection before storing, reads `target_slot` from the command poll,
    verifies that slot is free on the sensor with `loadModel`, and on a `409`
    or unreachable-server sync failure removes the newly stored template with
    `finger.deleteModel()` and reports the failed command. Local and Render
    server URLs and the existing WiFi/API-key credentials are preserved.
- Dashboard/member UI:
  - `MemberForm` fetches `/api/fingerprint-slots/` and shows inline
    free/taken/reserved state, blocking a taken slot before submit (the server
    repeats the check).
  - `DevicesPage` provides an optional target sensor slot input with the same
    inline availability feedback and clear server error toasts. Slot rows are
    refreshed after enrollment attempts.
- `GET /api/fingerprint-slots/` returns the complete 1–127 map with
  occupied/reserved/available totals.

### 15.2 Immutable audit trail

- New app `backend/audit/` (`AuditLog`, `record_audit()`, read-only serializer,
  viewset, URLs, read-only admin, migrations `audit.0001_initial`,
  `audit.0002_auditlog_target_type_choices` and
  `audit.0003_backfill_django_admin_actions`).
- Recorded events include:
  - Authentication: login success (`LOGIN`), failed login (`LOGIN_FAILED`),
    account registration (`REGISTER`), password reset requests/completions,
    Django admin sign-in success/failure.
  - Members: create/update/delete snapshots, template enrollment queue.
  - Slots: occupation, release, conflicts, remote reservation.
  - Devices: access grants/denials from device events, command claim, command
    result success/failure, enrollment success/failure.
  - Django admin: add/update/delete of entry logs, members, devices, device
    commands, fingerprint templates and user accounts via `AuditedAdminMixin`
    (with old → new snapshots; password hashes and template bytes excluded).
  - Settings: Brevo API key install/removal and deployment test email
    outcomes (key values are never stored; only fingerprints/source metadata).
- Migration `audit.0003_backfill_django_admin_actions` imports pre-existing
  Django admin `LogEntry` history (entry logs, members, roles, accounts, etc.)
  into `AuditLog` so earlier admin operations become visible immediately.
- Each row stores actor type/user/label, action, target type/id/label, outcome,
  UTC timestamp, source IP/device/channel, old/new JSON values, reason and
  metadata. `record_audit()` catches and logs its own failures so audit errors
  never break a scan, enrollment or dashboard request; it also normalises
  device principals so they are stored as `actor_type=DEVICE` rather than a
  `User` foreign key.
- `record_audit()` schedules an `audit_event` group broadcast on
  `transaction.on_commit`; the new administrator-only `AuditConsumer`
  (`/ws/audit/`) rejects non-staff accounts with code `4403`.
- `GET /api/audit-logs/` supports action/outcome/actor/target/channel/date/
  search filters and pagination. Staff/superusers only; public read-only
  accounts receive `403`.
- Frontend `/audit` page (`AuditTrailPage.jsx`) is wrapped in `AdminRoute`,
  linked in the sidebar Administration section, and shows filterable,
  expandable rows with old → new value and metadata panels. `useAuditSocket`
  subscribes to `/ws/audit/` for immediate updates (Live pill), with a silent
  20-second polling fallback; active filters and pagination are preserved.
- Django admin `AuditLogAdmin` blocks add/change/delete for all users.

### 15.3 Dashboard slot-count card

- `GET /api/dashboard/stats/` includes `slots`: total (127), occupied, reserved,
  available, percent used, last updated, legacy-aware `recent` rows and the
  complete `occupied_slots` list with owner/device/time.
- `SlotOccupancyCard.jsx` renders the prominent dashboard card: large
  `occupied / 127` number, percentage progress bar, Taken / Available /
  Reserved metrics and the full taken-slot list. Administrators see a Delete
  action on every taken slot; the confirmation dialog loads devices (selector
  shown when multiple exist, sending the hardware `device_id`), warns that the
  AS608 template and database records will be erased, deletes the slot from
  the system immediately, queues sensor cleanup (`DELETE_SLOT`) and polls live
  cleanup status. It refreshes the dashboard immediately after deletion and
  after live WebSocket events.
- Dashboard charts are interactive and use the shared palette (Member
  `#16a34a`, Visitor `#2563eb`, Unknown `#dc2626`, Enrolled `#d97706`,
  primary indigo `#4f46e5`): the 7-day traffic chart supports series toggles,
  stacked/separate modes, totals, busiest-day and unknown-alert insights;
  Today’s mix shows granted/denied summaries and an interactive legend; Hourly
  activity highlights peak/current hour and lets users click a bar to inspect
  that hour.

### 15.4 Big live confirmation cards

- `AccessConfirmationPopup.jsx` listens to live dashboard WebSocket events and
  renders one large payment-confirmation-style card at the top of
  `DashboardPage` (above the stats grid and the “Fingerprint slots taken”
  card):
  - **Green** filled circle with thick check — `Access granted successfully`
    for members, with role-aware profile panel.
  - **Blue** filled circle with thick check — `Visitor entry confirmed`.
  - **Red** filled circle with an **X** — `Intruder detected`, message that
    access was denied and an unknown-person placeholder instead of a photo.
  - **Amber** filled circle with fingerprint icon — `Fingerprint enrolled
    successfully`.
- The card combines the confirmation template (big animated circle, pulsing
  halos, eyebrow, bold headline, subtitle) and person details (photo/initials,
  role badge, full name, username, phone, email, sensor slot, device and
  timestamp) inside a single white rounded card with a tone-colored top accent
  and tinted profile panel. It replays its spring/pop/halo animation for each
  event and remains visible as the latest-event banner at the top of the
  dashboard: `loadDashboard` seeds it from the newest log row, live WebSocket
  events replace it immediately, and the user can dismiss it manually (the next
  event or manual refresh shows it again). Uses `role="alert"`/
  `aria-live="assertive"` and respects `prefers-reduced-motion`.

### 15.5 Professional Reports page

- `ReportsPage.jsx` uses `GET /api/logs/report-summary/` plus
  `GET /api/logs/?page_size=10` for a live preview. It provides:
  - Report header with generated time, server timezone, first/latest event and
    slot occupancy badge.
  - Filters: date from/to, activity type, device, debounced search plus quick
    date presets and removable active-filter chips (all applied identically to
    preview and exports).
  - Five summary cards (total, members granted, visitors granted, unknown /
    denied, enrollments), a colour-coded activity-mix breakdown, live vs
    buffered sync source breakdown, per-device activity bars and status legend.
  - Upgraded CSV/PDF export cards with descriptions, feature lists and
    administrator-only download buttons.
  - Preview table with person/description, device, role, slot, source and alert
    status.
  - “What every report field means” guide documenting timestamps, status
    definitions, person snapshot/contact fields, device/slot, live vs buffered
    source and notification status.
- Backend exports (`backend/logs/reports.py`):
  - CSV has all 14 columns and UTF-8 BOM for Excel, complete matching history.
  - PDF is landscape A4 with a branded indigo header band, generated metadata,
    timezone, filter summary, colour-coded summary cards, activity-mix strip,
    status legend cards, detailed table with status colour accents and
    descriptions, continuation page headers, page-numbered footer and a
    truncation notice when capped at 3,000 rows.

### 15.6 Tests and deployment notes

New/updated test modules:

```powershell
cd backend
python manage.py test audit members logs devices
```

Covers audit immutability/permissions/filters, login audit, Django admin
action auditing and sensitive-field snapshot exclusion, slot registry
conflicts/reservations/release/deletion, explicit target-slot remote enrollment,
enrollment slot-taken semantics (including failed/expired rollback and
reservation release), remote `DELETE_SLOT` success/failure/expiry, device
`ENROLLED` 409 handling, grant/deny audits, dashboard slot summary, report
summary and CSV/PDF exports. Existing `accounts`, `config`, `notifications`,
`devices` tests remain in place.

After deploying the backend, run `python manage.py migrate` (or let the host
release step run it) before using the new slot/audit fields. New migrations
`audit.0004_alter_auditlog_action` and
`devices.0007_alter_devicecommand_command_and_more` add the slot-delete audit
actions and `DELETE_SLOT` command choice. Flash the updated ESP32 firmware so
the terminal can claim and execute `DELETE_SLOT` commands. The audit backfill
migration (`audit.0003_backfill_django_admin_actions`) also runs then and makes
past Django admin actions visible on the Audit trail page. The dashboard
requires no new environment variables; live audit updates reuse the existing
ASGI/Channels WebSocket service (`/ws/audit/`).

---

*Built as a monorepo: Django backend, React dashboard, PostgreSQL, Channels,
JWT, API-key device auth, encrypted templates, live WebSocket feed and HTML
email alerts.*
