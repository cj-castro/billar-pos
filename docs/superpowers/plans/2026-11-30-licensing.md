# Licensing (phase 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every install runs on an Ed25519-signed license; unpaid installs go warning → grace → read-only → locked without ever stopping mid-shift; CJ issues renewals from his Mac and they arrive by updater or pasted code.

**Architecture:** A pure verifier/stage module (`license_core.py`) is wrapped by a DB-backed service (`license_svc.py`) that stores the license and dates in `settings`; one Flask `before_request` hook enforces read-only/locked on the server; `/api/v1/license` serves status, paste and data export. The web shows banners, a Licencia section and a lock screen. The updater fetches `billar-pos-license:<install_id>` nightly and applies it through a backend CLI. CJ's Mac tool signs, records payments in a private registry and publishes the license image.

**Tech Stack:** Flask 3 + SQLAlchemy + PostgreSQL, `cryptography` (Ed25519), React + TypeScript + react-i18next, Python updater (stdlib, docker CLI), Python CLI on macOS.

**Spec:** `docs/superpowers/specs/2026-11-30-licensing-design.md`

## Changes after review (2026-12-01)

The code follows the spec's updated sections, which override the lines below:
"Trusted date" (adds `license.seen_wall_at`, `license.jump_from`,
`license.jump_to`; the trusted date moves with wall time at every check; a jump
ahead is forgiven when the clock comes back), the unreadable-code rule (counts as
no license), "Delivery of new licenses" (the updater applies every night, not
only when the code differs), and Task 8 (the owner's public key in
`license_key.PUBLIC_KEYS` plus a release-check vector test signed with it).

## Global Constraints

- Never change `mobile/`. Never put a private key in the repo, an image, a test fixture used in production, or a bar.
- Code format: `BPL1.` + base64url(payload JSON, no padding) + `.` + base64url(64-byte Ed25519 signature, no padding). Signature is over the exact payload bytes.
- Payload fields: `v` (1), `license_id`, `bar_id`, `bar_name`, `install_id`, `plan`, `issued_at` (UTC ISO-8601 `Z`), `paid_until` (`YYYY-MM-DD` or `null`), `grace_days` (14), `readonly_days` (30).
- Defaults: warning 14 days, grace 14, read-only 30, activation 14, drawer hold max 36 hours, clock tolerance 24 hours, stage cache 60 seconds.
- Stage names (API values): `ok`, `warning`, `activation`, `grace`, `read_only`, `locked`.
- Dates are the venue's local calendar (`venue_svc` time zone); a stage boundary starts at 00:00 local of that day.
- Settings keys (all strings): `license.install_id`, `license.code`, `license.first_unlicensed_at`, `license.max_seen_at`.
- Error codes: 403 `LICENSE_READ_ONLY`, 403 `LICENSE_LOCKED`; paste errors 422 `LICENSE_INVALID` / `LICENSE_OTHER_INSTALL` / `LICENSE_OLDER`.
- Never-mid-shift: a stricter stage waits while a cash session is open, for at most 36 hours after it was due.
- Applying a newer valid license resets `license.max_seen_at` to max(now, `issued_at`).
- Money in integer cents (unchanged); UI strings in both `es.ts` and `en.ts`; owner = role `ADMIN`.
- Backend tests: plain scripts on a `*scratch*` DB in `backend/tests/ci_suite.txt`. Updater tests: plain scripts `python -m tests.<name>` in `updater/tests`. No pytest.
- CJ commits; executors stage only (`git add`), never commit/push.

## Review Focus

1. A paying bar whose drawer is open across midnight of a stage change keeps working all night → test 2.6.
2. Bola 8 (`paid_until: null`) stays `ok` whatever the date or clock → test 1.9.
3. A pasted code with stray spaces/newlines (WhatsApp copy) is accepted → test 1.4.
4. A locked install still answers `/api/v1/health` and `/api/v1/auth/*`, so the updater and login work → test 3.4.
5. The updater with no license image published (normal for weeks) neither fails nor posts to Slack → test 5.2.

---

### Task 1: Pure license core (format, verify, stages)

**Files:** Create `backend/app/services/license_core.py`, `backend/app/services/license_key.py`, `backend/tests/test_license_core.py`, `backend/tests/fixtures/license_test_vectors.json`. Modify `backend/requirements.txt` (add `cryptography==43.0.3`), `backend/tests/ci_suite.txt`.

**Interfaces — Produces:**
- `license_key.PUBLIC_KEYS: list[str]` — base64 raw 32-byte Ed25519 public keys. Initially `[]` (Task 7 adds CJ's real key).
- `license_core.parse_and_verify(code: str, public_keys: list[str]) -> dict` — strips all whitespace; returns the payload dict; raises `LicenseError(code)` with `code` in `{'LICENSE_INVALID'}` for bad prefix/base64/JSON/signature/`v != 1`/missing field.
- `license_core.sign(payload: dict, private_key_b64: str) -> str` — builds a code (used by tests and CJ's tool; deterministic JSON: `json.dumps(payload, sort_keys=True, separators=(',', ':'))`).
- `license_core.compute_stage(*, payload: dict|None, today: date, first_unlicensed: date|None) -> tuple[str, int|None]` — returns `(stage, days_left)` with no drawer/clock logic (Task 2 adds those). `days_left` = days until the next stricter stage (None for perpetual `ok`).
- `class LicenseError(Exception)` with attribute `.code`.

- [ ] **Step 1: Failing tests** in `test_license_core.py` (no DB). Generate a TEST key pair once and store private+public in `fixtures/license_test_vectors.json` together with 3 signed codes (perpetual, dated, other install). Checks:
  - `1.1` sign → parse_and_verify round trip returns the same payload.
  - `1.2` a flipped signature byte → `LICENSE_INVALID`; wrong prefix `BPL2.` → `LICENSE_INVALID`; `v: 2` → `LICENSE_INVALID`.
  - `1.3` verify with an empty `public_keys` list → `LICENSE_INVALID`.
  - `1.4` the code with spaces and `\n` inserted every 40 chars verifies.
  - `1.5` paid_until 2027-01-31 (`days_left` = days until the next stricter stage begins): 2027-01-17 → (`ok`, 1); 2027-01-18 → (`warning`, 14); 2027-01-31 → (`warning`, 1); 2027-02-01 → (`grace`, 14); 2027-02-14 → (`grace`, 1); 2027-02-15 → (`read_only`, 30); 2027-03-16 → (`read_only`, 1); 2027-03-17 → (`locked`, None).
  - `1.6` no license, first_unlicensed 2027-01-01: 2027-01-01 → (`activation`, 14); 2027-01-14 → (`activation`, 1); 2027-01-15 → (`read_only`, 30); 2027-02-14 → (`locked`, None).
  - `1.7` the vectors file's codes verify with its public key (shared vector also used by Task 6).
  - `1.9` `paid_until: null` → `ok` for 1990-01-01 and 2100-01-01.
- [ ] **Step 2:** run `python -m tests.test_license_core` (inside the backend image, as in the CI suite) → FAIL (module missing).
- [ ] **Step 3:** implement with `cryptography.hazmat.primitives.asymmetric.ed25519`.
- [ ] **Step 4:** full backend suite on a fresh scratch DB → all pass. Stage files.

### Task 2: DB-backed license service (install id, stored license, drawer hold, clock)

**Files:** Create `backend/app/services/license_svc.py`, `backend/tests/test_license_svc.py`; modify `backend/app/__init__.py` (CLI commands), `ci_suite.txt`.

**Interfaces — Consumes:** Task 1. **Produces:**
- `license_svc.install_id() -> str` — creates the uuid in `license.install_id` on first call.
- `license_svc.status(now: datetime|None = None) -> dict` — `{stage, days_left, bar_name, paid_until, license_id, install_id, clock_behind: bool, perpetual: bool}`; cached 60 s (cache keyed by nothing; `apply()` clears it).
- `license_svc.apply(code: str, now: datetime|None = None) -> dict` — verifies, requires `install_id` match (`LICENSE_OTHER_INSTALL`), requires `issued_at` newer than the stored one (`LICENSE_OLDER`), stores it, resets `max_seen_at`, clears cache, returns `status()`.
- CLI: `flask license-info [--install-id]` (prints JSON status, or only the id), `flask license-apply CODE` (exit 0 on success, 1 with the error code).
- Rules: trusted now = `max(now, ...)` handling per spec: `max_seen_at` = max(stored, now, latest `tickets.closed_at`/`opened_at`, latest `cash_sessions.opened_at`/`closed_at`); if `now < max_seen_at - 24h`, compute with `max_seen_at` and set `clock_behind`. First call with no license stores `first_unlicensed_at` (local date). Drawer hold: if a cash session is OPEN and the computed stage is stricter than the stage for (due_date - 1 day), keep the earlier stage while `now < due_start + 36h`, where `due_start` = 00:00 local of the day the stricter stage begins.

- [ ] **Step 1: Failing tests** (scratch DB; set the stored code and dates directly; inject `now`): `2.1` install_id stable across calls; `2.2` apply accepts the test vector for this install (create a code with the TEST key for `install_id()` and pass `public_keys` via monkeypatching `license_key.PUBLIC_KEYS`), rejects other install / older / garbage with the right codes; `2.3` first_unlicensed recorded once; `2.4` clock 3 days behind latest ticket → `clock_behind` and stage from max_seen; 2 hours behind → not flagged; `2.5` applying a newer license with the clock fixed clears `clock_behind`; `2.6` drawer OPEN when grace→read_only boundary passes: at boundary+10 h stage stays `grace`; at boundary+37 h → `read_only`; drawer closed → `read_only` immediately; `2.7` `flask license-apply` exit codes and `license-info --install-id` output.
- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** full suite → pass. Stage.

### Task 3: Enforcement hook and `/api/v1/license` endpoints

**Files:** Create `backend/app/api/license.py`, `backend/tests/test_license_api.py`; modify `backend/app/__init__.py` (register blueprint at `/api/v1/license`, register hook), `backend/app/api/settings.py` (`PUT` refuses `license.*` with 403), `ci_suite.txt`.

**Interfaces — Consumes:** Task 2. **Produces:**
- `GET /api/v1/license` (any logged-in user): `{stage, days_left, bar_name, clock_behind, perpetual}`; ADMIN also gets `install_id`, `paid_until`, `license_id`.
- `POST /api/v1/license` (ADMIN) `{code}` → 200 status or 422 `{error: LICENSE_*}`; audit `LICENSE_APPLIED`.
- `GET /api/v1/license/export` (ADMIN) → `application/zip`, one `<table>.csv` per table in `public` (excluding `schema_migrations`), via `COPY ... TO STDOUT WITH CSV HEADER`; audit `LICENSE_DATA_EXPORT`.
- Hook: read-only blocks endpoints `cash.open_session`, `tickets.open_ticket`, `tickets.open_staff_ticket`, `waiting_list.<assign endpoint>` and `tickets.move_items` **only when it would create a new ticket**; locked blocks every request except: `OPTIONS`, `/api/v1/health*`, `/api/v1/auth/*`, `/api/v1/venue`, `/api/v1/license*`, and non-`/api/` paths. Response JSON `{error, message_es, message_en}`. **There is no switch to turn the hook off** (an env var would let any customer skip the license). Existing tests are unaffected: a fresh scratch DB has no license, so it is in `activation` on day one, where nothing is blocked. License tests reach the other stages by writing `license.*` settings and injecting `now`.

- [ ] **Step 1: Failing tests:** `3.1` GET shape for ADMIN vs WAITER; `3.2` POST good/bad codes, audit row; `3.3` read_only: `POST /cash/open` and `POST /tickets` → 403 `LICENSE_READ_ONLY`; adding an item to an existing open ticket and closing it still work; `3.4` locked: `GET /api/v1/floor`-style endpoint → 403 `LICENSE_LOCKED`; `/api/v1/health`, `/api/v1/auth/login`, `/api/v1/license`, export → allowed; `3.5` applying a newer license unlocks within one request (cache cleared); `3.6` `PUT /api/v1/settings/license.code` → 403; `3.7` export zip has `tickets.csv` and `settings.csv`, WAITER → 403.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** full suite → pass (proves the existing suite runs under `activation`). Stage.

### Task 4: Web screens (banner, Configuración → Licencia, lock screen)

**Files:** Create `frontend/src/components/LicenseBanner.tsx`, `frontend/src/components/LicenseSettings.tsx`, `frontend/src/pages/LicenseLockPage.tsx`; modify `frontend/src/App.tsx` (banner above routes; when stage is `locked`, every route except `/login` renders `LicenseLockPage`), `frontend/src/pages/manager/SettingsPage.tsx` (owner section after `FixedCostsSettings`, anchor `id="licencia"`), `frontend/src/api/client.ts` (on 403 `LICENSE_LOCKED` invalidate the `['license']` query), `es.ts`, `en.ts` (section `license`).

**Interfaces — Consumes:** Task 3 endpoints. **Produces:** query key `['license']` polling every 5 min.

- [ ] Banner: owner-only for `warning`/`activation`; everyone for `grace`/`read_only`; yellow for warning/activation, red otherwise; texts with `days_left`; owner link to `/manager/settings#licencia`; clock warning line when `clock_behind`.
- [ ] Licencia section: bar name, stage, paid until (or "Sin vencimiento"), install id + copy button, paste box (POST, toast on result), "Descargar mis datos" (downloads the zip).
- [ ] Lock page: bar name, "Licencia vencida", fixed help text key `license.lockHelp` (CJ fills the payment details later), install id; owner sees paste box and download; others "Habla con el dueño".
- [ ] Refused actions show the server `message_es`/`message_en` (existing toasts already show `message`; map by current language).
- [ ] `cd frontend && npm run build` → no errors. Stage.

### Task 5: Updater fetches and applies the license

**Files:** modify `updater/updater/ops.py` (`pull_license(install_id) -> str|None`, `backend_license_info() -> dict`, `backend_license_apply(code) -> bool`), `updater/updater/run.py` (`sync_license(ops, log)` called once per night before the update attempt and by `run-now`), `updater/tests/test_ops.py`, `updater/tests/test_run.py`.

**Interfaces — Consumes:** Task 2 CLI. Image: `<registry>/billar-pos-license:<install_id>` containing `/license/code.txt`.
- `pull_license`: `docker pull`; not found/unauthorized → `None` (no exception); else `docker create` + `docker cp /license/code.txt` → text.
- apply via `docker compose exec -T backend flask license-apply <code>`; info via `... flask license-info`.
- `sync_license` applies only when the fetched code differs from the stored one; never restarts anything; never posts to Slack except on `LICENSE_OTHER_INSTALL`/`LICENSE_INVALID` from a published image (one warning line).

- [ ] Tests with `FakeRunner`: `5.1` new code → apply called once; `5.2` pull fails "manifest unknown" → no apply, no notify, outcome unaffected; `5.3` same code as stored → no apply; `5.4` apply returns `LICENSE_OTHER_INSTALL` → one notify; `5.5` sync_license runs before update and its failure never blocks the update. `python -m tests.test_ops` and `tests.test_run` pass. Stage.

### Task 6: CJ's license tool

**Files:** create `scripts/license/billar-license` (Python 3, executable), `scripts/license/README.md`, `scripts/license/test_billar_license.py` (plain script), `scripts/license/requirements.txt` (`cryptography==43.0.3`).

**Interfaces — Consumes:** Task 1 format (import `backend/app/services/license_core.py` by path, so signing and verifying share one implementation). Registry path: `$BILLAR_LICENSE_REGISTRY` or `~/billar-licenses/registry.json`; key: `$BILLAR_LICENSE_KEY` or `~/.billar-license/private.pem` (mode 600, refuse otherwise). Commands exactly as the spec: `keygen`, `bar add`, `bar set-install`, `paid`, `issue`, `list`; `paid`/`issue` print the code and run `publish` unless `--no-publish`; `publish` = `docker build` from a temp dir (`FROM scratch`, `COPY code.txt /license/code.txt`) tagged `ghcr.io/cj-castro/billar-pos-license:<install_id>` + `docker push`.

- [ ] Tests (temp HOME, TEST key from Task 1 vectors, `--no-publish`): `6.1` keygen writes 600 file and prints a 44-char public key; `6.2` rule: `paid_until` = (max(today, current paid_until + 1 day) + N calendar months) − 1 day; e.g. no date, today 2027-01-10, `--months 1` → 2027-02-09; `6.3` paying early extends from the current paid_until; `6.4` `--perpetual` bar issues `paid_until: null`; `6.5` the printed code verifies with `license_core.parse_and_verify`; `6.6` payments are recorded with method and note; `6.7` refuses to run if the key file is group/world readable. Stage.

### Task 7: Factory template, rollout runbook, real public key (needs CJ)

**Files:** modify `scripts/deploy/New-FactoryTemplate.ps1` (after the dump is restored to the template DB: `DELETE FROM settings WHERE key LIKE 'license.%'`), create `docs/DEPLOY-LICENSING.md`, modify `backend/app/services/license_key.py`.

- [ ] Runbook in plain language: CJ creates the private repo `billar-licenses`, clones it to `~/billar-licenses`; runs `keygen` and stores the private key backup offline; gives Claude the PUBLIC key; reads Bola 8's install id (`docker compose -f docker-compose.bar.yml exec backend flask license-info --install-id`, available only after the release ships — so: ship, then within 14 days `bar add bola8 --perpetual --install-id …` + `issue bola8`); checks Configuración → Licencia shows "Sin vencimiento".
- [ ] **Controller stop:** ask CJ to run `keygen` and send the public key; put it in `PUBLIC_KEYS`; Task 1's tests still use the TEST key via injection. Full suite + build pass. Stage.
