# License Admin Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local web page (`billar-license web`) on CJ's Mac to manage customers, payments and license codes, on a SQLite database shared with the `billar-license` command-line tool.

**Architecture:** A small package `scripts/license/licadmin/` holds the database layer (`store.py`), the business operations and signing (`service.py`) and the Flask app (`web.py` + templates). The existing `billar-license` script becomes a thin command-line front end over `service.py` and gains a `web` command. Signing still goes only through `backend/app/services/license_core.py`, loaded by path.

**Tech Stack:** Python 3, sqlite3 (stdlib), Flask 3.x, cryptography 43.0.3, server-rendered Jinja templates, one local stylesheet.

**Spec:** `docs/superpowers/specs/2026-12-01-license-admin-web-design.md`

**Branch:** `feat/license-admin` from `main` once `feat/licensing` is merged (it carries `scripts/license/` and `license_core.py`). If it is not merged yet, branch from `feat/licensing`.

## Global Constraints

- Runs on CJ's Mac only; Flask binds `127.0.0.1` only; default port `8765`, `--port` to change.
- Reject any request whose `Host` header is not `127.0.0.1:<port>` or `localhost:<port>` (403). Every POST must carry the per-run secret token as form field `csrf` (403 otherwise). The token is random per run (`secrets.token_urlsafe(32)`).
- The private key (`~/.billar-license/private.pem`, `BILLAR_LICENSE_KEY` overrides) is loaded only at the moment of signing; it is never stored in the database, the app config, a template, a log or the JSON export.
- Every new code is verified against the signer's own public key AND the POS's `PUBLIC_KEYS` (`backend/app/services/license_key.py`, `BILLAR_LICENSE_PUBLIC_KEYS_FILE` overrides) before it is saved or shown. Wrong key → no code; a payment already saved stays saved.
- Database: `~/billar-licenses/licenses.db`; `BILLAR_LICENSE_DB` overrides. JSON export `registry-export.json` in the same folder, written after every change, never read.
- `BILLAR_LICENSE_REGISTRY` goes away. If `registry.json` exists next to the database path and the database does not, import it once, then rename it `registry.json.imported`.
- Paid-until rule unchanged: `new_paid_until(current, months, today)`; `BILLAR_LICENSE_TODAY` stays a test hook.
- Methods: `transfer`, `cash`, `card`, `oxxo`. Money in integer cents, shown as `$1,500` (cents shown only when not zero: `$1,500.50`).
- License payload unchanged: `v`, `license_id`, `bar_id`, `bar_name`, `install_id`, `plan`, `issued_at`, `paid_until`, `grace_days` 14, `readonly_days` 30.
- Publish unchanged: `docker build` + `docker push` of `ghcr.io/cj-castro/billar-pos-license:<install_id>`; `BILLAR_LICENSE_DOCKER` overrides the docker binary.
- UI and messages in Spanish only. Stage labels: ok → "ok", warning → "vence pronto", grace → "gracia", read_only → "solo lectura", locked → "bloqueado", no license → "sin licencia".
- No CDN or network assets: one local stylesheet. Plain-script tests (no pytest), not in CI. Never touch `mobile/`, the POS backend code (except reading `license_core.py` / `license_key.py`), or the updater.

## Review Focus

1. A page from another website posting to `localhost:8765` (no token, or a foreign `Host`) → 403 and nothing changes → test 3.2.
2. Payment form submitted twice (double click, or refresh after saving) → exactly one payment → test 4.2.
3. Amount typed as `1500`, `1,500`, `$1,500.50`, empty → 150000 / 150000 / 150050 / NULL; `abc` or `-5` → Spanish error, nothing saved → test 1.6.
4. Docker missing or not logged in → code still shown, license "no publicado", "Publicar" retries → test 4.4.
5. Private key does not match the POS key → payment saved, no code shown, red "pago sin código" with "Emitir código" → test 4.5.

---

### Task 1: Database and operations (`store.py`, `service.py`)

**Files:**
- Create: `scripts/license/licadmin/__init__.py`, `scripts/license/licadmin/store.py`, `scripts/license/licadmin/service.py`
- Create: `scripts/license/test_licadmin_service.py`
- Read for moving code: `scripts/license/billar-license` (helpers `clean_install_id`, `load_private_key`, `pub_b64`, `private_b64`, `add_months`, `new_paid_until`, `issue_license`, `publish`, `system_public_keys`, `today`)

**Interfaces:**
- Produces (`store.py`): `open_db(path: str | None = None) -> sqlite3.Connection` (row factory `sqlite3.Row`, foreign keys on, creates the schema if missing, runs the one-time `registry.json` import); `db_path() -> str`.
- Schema: `bars(id TEXT PRIMARY KEY, name TEXT NOT NULL, contact_name TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', install_id TEXT NOT NULL, plan TEXT NOT NULL DEFAULT 'standard', perpetual INTEGER NOT NULL DEFAULT 0, paid_until TEXT, notes TEXT NOT NULL DEFAULT '', archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)`; `payments(id INTEGER PRIMARY KEY, bar_id TEXT NOT NULL REFERENCES bars(id), date TEXT NOT NULL, months INTEGER NOT NULL, method TEXT NOT NULL, amount_cents INTEGER, note TEXT NOT NULL DEFAULT '', paid_until_after TEXT NOT NULL, nonce TEXT UNIQUE, created_at TEXT NOT NULL)`; `licenses(license_id TEXT PRIMARY KEY, bar_id TEXT NOT NULL REFERENCES bars(id), issued_at TEXT NOT NULL, paid_until TEXT, code TEXT NOT NULL, published_at TEXT, publish_error TEXT)`.
- Produces (`service.py`), every function takes `conn` first, raises `Fail(msg_es)` on a user error, commits its own change and then rewrites the JSON export:
  - `class Fail(Exception)`
  - `add_bar(conn, bar_id, name, install_id, *, contact_name='', phone='', plan='standard', perpetual=False, notes='') -> dict`
  - `edit_bar(conn, bar_id, *, name, contact_name, phone, notes, plan, perpetual) -> dict`
  - `set_install(conn, bar_id, install_id) -> dict`
  - `set_archived(conn, bar_id, archived: bool) -> dict`
  - `parse_amount(text: str) -> int | None`
  - `register_payment(conn, bar_id, months, method, *, amount_cents=None, note='', nonce=None) -> dict` (a repeated `nonce` returns the existing payment and records nothing)
  - `issue_code(conn, bar_id) -> dict` → `{license_id, code, paid_until, issued_at}`
  - `pay_and_issue(conn, bar_id, months, method, *, amount_cents=None, note='', nonce=None) -> dict` → `{payment, license (dict|None), sign_error (str|None)}`
  - `publish_license(conn, license_id) -> bool` (sets `published_at` or `publish_error`)
  - `list_bars(conn, *, include_archived=False) -> list[dict]` each `{id, name, paid_until, perpetual, stage, stage_label, days_left, last_payment (dict|None), needs_code, archived}`
  - `get_bar(conn, bar_id) -> dict` (bar fields + `payments` newest first + `licenses` newest first + `stage`, `stage_label`, `needs_code`)
  - `whatsapp_url(phone, bar_name, code, paid_until) -> str | None`
  - `backup_status(folder) -> str` (`'clean'`, `'dirty'`, `'no-git'`), `backup(folder) -> tuple[bool, str]`

Rules the tests pin:
- `stage` comes from the bar's latest license (what the bar really has): no license → `'none'` ("sin licencia"); else `license_core.compute_stage(payload={'paid_until': lic.paid_until, 'grace_days': 14, 'readonly_days': 30}, today=today(), first_unlicensed=None)`.
- `needs_code` is True when the bar is not archived and either it is perpetual with no license whose `paid_until` is NULL, or it has a `paid_until` and its latest license's `paid_until` differs (or it has no license).
- `list_bars` order: locked, read_only, grace, warning, none, then ok by `paid_until` ascending, then perpetual; ties by name.
- Archived bars: `register_payment`, `pay_and_issue`, `issue_code` raise `Fail`.
- `edit_bar` switching `perpetual` off leaves `paid_until` as it was (NULL for a bar that never paid), so `issue_code` raises the existing "no tiene pagos" `Fail`.
- `whatsapp_url`: keep digits only; 10 digits → prefix `52`; 12 digits starting `52` → as is; anything else → None. Text (URL-encoded): `"Licencia de {bar_name}, pagada hasta {paid_until or 'sin vencimiento'}:\n{code}\nPégala en Configuración → Licencia."`
- `backup`: in `folder`, `git add licenses.db registry-export.json`, `git commit -m "Licencias: respaldo <YYYY-MM-DD HH:MM>"`, `git push`; returns `(ok, combined output)`; nothing to commit counts as ok.

- [ ] **Step 1: Write the failing tests** in `test_licadmin_service.py` (style of `test_billar_license.py`: `check()`, temp folder, test key from `backend/tests/fixtures/license_test_vectors.json` written to a temp `private.pem` mode 600, `BILLAR_LICENSE_PUBLIC_KEYS_FILE` pointing at a stand-in with the TEST public key, `BILLAR_LICENSE_TODAY='2027-01-10'`, fake docker script):
  - `1.1` `open_db` on an empty folder creates the three tables; a second `open_db` keeps the data.
  - `1.2` import: a `registry.json` with one bar, one payment, one license → rows in all three tables, file renamed `registry.json.imported`; an existing database is never re-imported.
  - `1.3` `add_bar` + `pay_and_issue(months=1, method='cash', amount_cents=150000)` → `paid_until == '2027-02-09'`, code verifies with the TEST key and carries `bar_id`, `install_id`, `paid_until`; early second payment → `'2027-03-09'`.
  - `1.4` perpetual bar: `issue_code` → `paid_until is None`; `register_payment` on it raises `Fail`.
  - `1.5` `list_bars` order with one bar per stage (dates chosen with `BILLAR_LICENSE_TODAY`), plus one perpetual and one with no license; archived bar hidden unless `include_archived=True`.
  - `1.6` `parse_amount`: `'1500'`→150000, `'1,500'`→150000, `'$1,500.50'`→150050, `''`→None, `'abc'` and `'-5'` raise `Fail`.
  - `1.7` `needs_code`: payment saved with signing forced to fail (`BILLAR_LICENSE_TEST_FAIL_SIGN=1`) → `pay_and_issue` returns `license None`, `sign_error` set, payment row exists, `get_bar(...)['needs_code'] is True`; a later `issue_code` clears it.
  - `1.8` wrong key: stand-in POS keys file holding another public key → `pay_and_issue` saves the payment, returns no license and a Spanish `sign_error`.
  - `1.9` `publish_license` with fake docker ok → `published_at` set; failing docker → returns False, `publish_error` set, code still in the row.
  - `1.10` export: after any change `registry-export.json` exists, parses, lists the bar, and contains neither `PRIVATE` nor the test private key text.
  - `1.11` `whatsapp_url('33 1234 5678', ...)` starts `https://wa.me/523312345678?text=`; `'+52 33 1234 5678'` same number; `'123'` → None.
  - `1.12` archived bar: `pay_and_issue` and `issue_code` raise `Fail`; `set_archived(False)` allows them again.
  - `1.13` `nonce`: `register_payment(..., nonce='n1')` twice → one payment row.
  - `1.14` `backup` in a temp git repo with a bare remote → ok, remote has the commit; `backup_status` `'dirty'` before, `'clean'` after; a folder without git → `'no-git'`.
- [ ] **Step 2: Run** `python3 scripts/license/test_licadmin_service.py` → fails on the missing package.
- [ ] **Step 3: Implement** `store.py` and `service.py`. Move the helpers listed above out of `billar-license` into `service.py` unchanged in behaviour (the CLI is rewired in Task 2).
- [ ] **Step 4: Run** the test → `ALL PASS`. Run `python3 scripts/license/test_billar_license.py` → still `ALL PASS` (the CLI is untouched so far).
- [ ] **Step 5: Stage** (`git add`; commit only on CJ's word).

### Task 2: Command-line tool on the database

**Files:**
- Modify: `scripts/license/billar-license` (commands call `licadmin.service`; add options; keep `keygen` here)
- Modify: `scripts/license/test_billar_license.py` (`BILLAR_LICENSE_REGISTRY` → `BILLAR_LICENSE_DB`; registry reads → SQL reads; new option tests)

**Interfaces:**
- Consumes: Task 1 `service.*`, `store.open_db`.
- Produces: same commands and output as today (`docs/DEPLOY-LICENSING.md`), plus `bar add --contact TEXT --phone TEXT`, `paid --amount TEXT` (parsed with `parse_amount`). A stub `web` subcommand is added in Task 3.

- [ ] **Step 1: Update the tests first:** every existing check keeps its meaning, reading from the database instead of the JSON file. Add `2.1` `bar add --contact "Juan" --phone "3312345678"` stored; `2.2` `paid --amount "1,500"` stores 150000; `paid --amount abc` exits 1 with a Spanish message and records nothing; `2.3` `list` still prints `id | name | pagado hasta | etapa | último pago`.
- [ ] **Step 2: Run** → the new and rewritten checks fail.
- [ ] **Step 3: Rewire** the commands onto `service.py`; delete the moved helpers and the JSON registry code from the script.
- [ ] **Step 4: Run** `test_billar_license.py` and `test_licadmin_service.py` → `ALL PASS`.
- [ ] **Step 5: Stage.**

### Task 3: Web app — server, security, customer list and customer pages

**Files:**
- Create: `scripts/license/licadmin/web.py`, `scripts/license/licadmin/templates/` (`base.html`, `list.html`, `bar.html`, `bar_form.html`), `scripts/license/licadmin/static/style.css`
- Modify: `scripts/license/billar-license` (`web` command: `--port` default 8765, `--no-browser`)
- Modify: `scripts/license/requirements.txt` (add `flask==<current 3.x release from pip index versions flask>`)
- Create: `scripts/license/test_licadmin_web.py`

**Interfaces:**
- Consumes: Task 1 `service.*`.
- Produces: `create_app(*, db_path: str, token: str, port: int) -> Flask`; routes `GET /` (`?archivados=1`), `GET|POST /bar/nuevo`, `GET /bar/<id>`, `GET|POST /bar/<id>/editar`, `POST /bar/<id>/install`, `POST /bar/<id>/archivar`, `POST /bar/<id>/reactivar`. Every form includes `<input type="hidden" name="csrf" value="{{ csrf }}">`. Every POST redirects (POST-redirect-GET). `Fail` messages are shown on the form, with the typed values kept.
- `web` command: binds `127.0.0.1`, prints `Abre http://127.0.0.1:<port>/`, opens the browser unless `--no-browser`, Ctrl+C stops it.

- [ ] **Step 1: Write the failing tests** (Flask test client, `base_url='http://127.0.0.1:8765'`, temp database, test key as in Task 1):
  - `3.1` `GET /` lists bars in `list_bars` order with name, "Pagado hasta", stage label, last payment `15 dic · transfer · $1,500` style; archived hidden; `?archivados=1` shows them.
  - `3.2` POST `/bar/nuevo` without `csrf` → 403, no bar; with a wrong `csrf` → 403; any request with `Host: evil.example` or `Host: 127.0.0.1:9999` → 403.
  - `3.3` POST `/bar/nuevo` (valid) → 302 to `/bar/<id>`; bad install ID → 200 with the Spanish message and the typed name kept; duplicate id → Spanish message.
  - `3.4` new bar with "Sin vencimiento" → a license is created at once and the redirect goes to its code screen (`/licencia/<license_id>`, built in Task 4: assert only the redirect target here).
  - `3.5` `/bar/<id>` shows contact, phone, install ID, payments (with amounts, "—" when empty) and codes; editar changes name/phone/notes/plan; switching "Sin vencimiento" requires the confirm checkbox `confirmar=1`, else a Spanish message and no change.
  - `3.5b` POST `/bar/<id>/install` with a new valid ID → stored; the bar page then shows "Install ID cambiado: reenvía el código" next to "Reenviar código"; a bad ID → Spanish message, no change.
  - `3.6` archivar hides the bar from `/` and its page shows "Reactivar" instead of the payment buttons.
  - `3.7` no page or response body contains the test private key text or `PRIVATE KEY`.
- [ ] **Step 2: Run** `python3 scripts/license/test_licadmin_web.py` → fails.
- [ ] **Step 3: Implement** `web.py`, templates, stylesheet and the `web` command. A fresh `sqlite3` connection per request (`flask.g`).
- [ ] **Step 4: Run** the web, service and CLI tests → `ALL PASS`.
- [ ] **Step 5: Stage.**

### Task 4: Web app — payments, codes, publish, WhatsApp, backup

**Files:**
- Modify: `scripts/license/licadmin/web.py`; create templates `payment.html`, `license.html`; modify `base.html` (backup banner), `list.html`, `bar.html` (red "pago sin código" + "Emitir código")
- Modify: `scripts/license/test_licadmin_web.py`

**Interfaces:**
- Consumes: Task 1 `pay_and_issue`, `issue_code`, `publish_license`, `whatsapp_url`, `backup_status`, `backup`; Task 3 `create_app`.
- Produces: routes `GET|POST /bar/<id>/pago` (fields `months` default 1, `method`, `amount`, `note`, hidden `nonce` = `secrets.token_urlsafe(16)` per form render), `POST /bar/<id>/codigo` (re-send / emitir), `GET /licencia/<license_id>` (code, "Pagado hasta", Copiar button with a small inline script, publish status, WhatsApp link when `whatsapp_url` is not None), `POST /licencia/<license_id>/publicar`, `POST /respaldar`. After a payment or a new code, the page publishes, then redirects to `/licencia/<license_id>`. Base layout shows "Cambios sin respaldar" + a "Respaldar" button when `backup_status` is `'dirty'`, and a result line after a backup.

- [ ] **Step 1: Write the failing tests:**
  - `4.1` POST `/bar/<id>/pago` (1 month, transfer, `1,500`, note) → 302 to `/licencia/<lid>`; that page shows the code (verifies with the TEST key), "Pagado hasta 2027-02-09", "Publicada" (fake docker ok), a `https://wa.me/52…` link.
  - `4.2` the same form (same `nonce`) posted twice → one payment row; the second post also redirects to the same license screen.
  - `4.3` invalid amount `abc` → 200 with Spanish message, typed values kept, no payment.
  - `4.4` fake docker failing → license screen shows the code and "No publicada", and a "Publicar" form; POST `/licencia/<lid>/publicar` with docker fixed → "Publicada".
  - `4.5` POS keys file holding another key → payment saved; response is the bar page with the Spanish error, no `BPL1.` text anywhere, red "pago sin código" on `/` and on the bar page; POST `/bar/<id>/codigo` after fixing the keys file → code screen, marker gone.
  - `4.6` bar without phone → no WhatsApp link.
  - `4.7` POST `/respaldar` with a temp git repo + bare remote as the database folder → result line says the backup worked; banner gone; without git → Spanish message "Esta carpeta no es un repositorio git".
  - `4.8` archived bar: POST `/bar/<id>/pago` → Spanish message, no payment.
- [ ] **Step 2: Run** → fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the web, service and CLI tests → `ALL PASS`.
- [ ] **Step 5: Stage.**

### Task 5: Docs and a live check

**Files:**
- Modify: `scripts/license/README.md`, `docs/DEPLOY-LICENSING.md` (sections "One-time setup on the Mac", "A new customer", "Monthly renewal", "Reinstall": the page as the main way, the commands as the alternative; the virtual environment is now required because of Flask: `python3 -m venv ~/.billar-license-venv && ~/.billar-license-venv/bin/pip install -r .../scripts/license/requirements.txt`, alias with `~/.billar-license-venv/bin/python`; `registry.json` → `licenses.db`; "Respaldar" replaces the manual commit and push).

- [ ] **Step 1:** Update both documents; every command and screen name they mention must exist.
- [ ] **Step 2: Live check** in a temp folder with the TEST key (`BILLAR_LICENSE_KEY`, `BILLAR_LICENSE_DB`, `BILLAR_LICENSE_PUBLIC_KEYS_FILE`, fake docker): start `billar-license web --no-browser --port 8799` in the background, then with `curl` (cookie-free, reading the `csrf` from the form): add a bar, register a payment, fetch the code screen, check the code verifies; also `curl -H 'Host: evil.example'` → 403. Stop the server.
- [ ] **Step 3:** Run all three test scripts → `ALL PASS`; run the backend `test_license_core` only if `license_core.py` changed (it must not).
- [ ] **Step 4: Stage.** Commit, PR and merge only on CJ's word.

---

## Addendum tasks (spec "Addendum: plans and Docker", approved by CJ 2026-12-01)

Additional global constraints:
- Plan: name unique (trimmed, 1-40 chars), months integer 1-36, price integer cents ≥ 0 and ≤ 1,000,000,000; `active` flag; never deleted once used.
- Payment months = plan months × cantidad, still bounded 1-36; amount defaults to price × cantidad, editable, bounds as today.
- License payload `plan` = the plan name; a perpetual bar or a bar without a plan signs `"standard"` (unchanged default).
- Schema change by `open_db` only (no real database exists yet; CJ's test folder may hold one): `CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, months INTEGER NOT NULL, price_cents INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)`; add `bars.plan_id INTEGER REFERENCES plans(id)`, `payments.plan_id INTEGER`, `payments.plan_name TEXT` when missing (ALTER TABLE ADD COLUMN). The old `bars.plan` text column stays but is no longer used or shown.
- Install ID input: strip whitespace, quotes and trailing `.,;:` before the UUID check (service `clean_install_id`).
- Docker: never print, log or export the GitHub token; never publish the port beyond 127.0.0.1; key folder mounted read-only.

### Task 6: Plans in the database, service and CLI

**Files:** Modify `scripts/license/licadmin/store.py`, `service.py`, `scripts/license/billar-license`, `test_licadmin_service.py`, `test_billar_license.py`.

**Interfaces (service):** `add_plan(conn, name, months, price_cents) -> dict`; `edit_plan(conn, plan_id, *, name, months, price_cents) -> dict`; `set_plan_active(conn, plan_id, active: bool) -> dict`; `list_plans(conn, *, include_inactive=False) -> list[dict]` (each `{id, name, months, price_cents, active, in_use}`); `add_bar(..., plan_id=None)` and `edit_bar(..., plan_id)` replace the `plan` text argument; `register_payment` / `pay_and_issue(conn, bar_id, *, plan_id=None, quantity=1, months=None, method, amount_cents=None, note='', nonce=None)` — when `months` is None it comes from the plan (the given `plan_id`, else the bar's), error `Fail` if neither exists; `amount_cents` None → price × quantity; stores `plan_id`, `plan_name`. `get_bar`/`list_bars` add `plan_id`, `plan_name`. CLI: `plan add NAME --months N --price X`, `plan list`, `bar add --plan NAME`, `paid BAR [--plan NAME] [--quantity N] [--months N] [--amount X]` (`--months` optional now).

- [ ] Step 1: failing tests — `6.1` schema upgrade: an existing database without the new columns opens and gains them, data kept; `6.2` plan add/edit/deactivate, duplicate name, months 0/37, negative price → `Fail`; a plan in use can be deactivated, not deleted (no delete function exists); `6.3` bar with plan Anual (12 months, 1500000): `pay_and_issue(bar)` → paid_until +12 months, amount 1500000, payment `plan_name='Anual'`, code payload `plan == 'Anual'`; quantity 2 of a 12-month plan → 24 months; quantity 4 → `Fail` (48 > 36); explicit amount overrides; `6.4` bar without plan and no months → `Fail` with a Spanish message to choose a plan; `6.5` `clean_install_id(' "5ea441d2-2364-4d52-a76e-0e3803e44f64." ')` → the bare UUID; `6.6` CLI `plan add Mensual --months 1 --price 1500`, `plan list`, `bar add b1 ... --plan Mensual`, `paid b1 --method cash --no-publish` → +1 month, amount 150000.
- [ ] Step 2: run → fails. Step 3: implement. Step 4: all three suites ALL PASS (web suite must still pass: adapt only what the `plan` → `plan_id` change forces, with the web UI work left to Task 7). Step 5: stage.

### Task 7: Plans on the page

**Files:** Modify `scripts/license/licadmin/web.py`, templates (`base.html` nav link "Planes", `bar_form.html`, `payment.html`, `bar.html`, `list.html`), new `plans.html`, `plan_form.html`; `test_licadmin_web.py`.

**Interfaces:** routes `GET /planes` (`?inactivos=1`), `GET|POST /planes/nuevo`, `GET|POST /planes/<id>/editar`, `POST /planes/<id>/desactivar`, `POST /planes/<id>/activar`. Bar forms: plan `<select>` of active plans (plus the bar's current plan if inactive), "— sin plan —" allowed; when no active plan exists, a notice with a link to "Planes". Payment form: plan select (default the bar's), "Cantidad" (default 1), months shown read-only as "N meses" computed server-side, amount pre-filled with price × cantidad (a tiny static script may update the amount/months when the select or cantidad changes; without JS the server computes on submit when amount is empty). Bar page and list show the plan name.

- [ ] Step 1: failing tests — `7.1` `/planes` lists plans with months and `$1,500`; create/edit/deactivate with CSRF; inactive hidden unless `?inactivos=1`; `7.2` new bar with a plan select; edit changes plan; `7.3` payment with plan Anual and cantidad 1 and empty amount → paid_until +12 months, amount $15,000, code payload plan "Anual"; cantidad 4 of Anual → Spanish message, no payment; `7.4` no plans → the bar form and payment form show the "crea un plan" notice with a link; `7.5` install ID with a trailing "." is accepted; `7.6` every new POST form carries the csrf input; XSS in a plan name is escaped.
- [ ] Step 2: run → fails. Step 3: implement. Step 4: all suites ALL PASS. Step 5: stage.

### Task 8: Docker, test mode and docs

**Files:** Create `scripts/license/Dockerfile`, `scripts/license/docker-compose.yml`, `scripts/license/docker-compose.test.yml`, `scripts/license/docker-entrypoint.sh`, `scripts/license/.dockerignore` (or a root-level ignore file if the build context is the repo root — keep the context small: only `scripts/license/` and the two backend service files are needed); modify `scripts/license/billar-license` (`web --host`, default `127.0.0.1`), `docs/DEPLOY-LICENSING.md`, `scripts/license/README.md`.

**Decisions:** image `python:3.12-slim` + `git` + the static Docker CLI; installs `scripts/license/requirements.txt`; copies `scripts/license/` and `backend/app/services/license_core.py`, `license_key.py` keeping the relative layout the tool expects (`<root>/scripts/license/`, `<root>/backend/app/services/`); `git config --system --add safe.directory /data`; `ENV TZ=America/Mexico_City`. Entrypoint: if `/keys/github-token` exists and publishing is real, `docker login ghcr.io -u cj-castro --password-stdin` from the file (output suppressed) and set a git credential helper that answers `https://github.com` with the token read from the file at use time (never written elsewhere); then exec the command (default `billar-license web --host 0.0.0.0 --port 8765 --no-browser`). Compose service `licencias`: `ports: ["127.0.0.1:8765:8765"]`; volumes `~/.billar-license:/keys:ro`, `~/billar-licenses:/data`, `/var/run/docker.sock:/var/run/docker.sock`; env `BILLAR_LICENSE_KEY=/keys/private.pem`, `BILLAR_LICENSE_DB=/data/licenses.db`. Test override: data folder = a throwaway path given by `LICENSE_TEST_DIR`, `BILLAR_LICENSE_DOCKER=/bin/true`, no token login, git remote = a local bare repo inside that folder.

- [ ] Step 1: build the image; `docker run --rm <image> billar-license list` on an empty temp data folder → prints nothing, exit 0; `docker image inspect` shows no token or key inside.
- [ ] Step 2: test mode live check with the TEST key mounted as `/keys` (temp folder with the test private.pem and a fake `github-token` file), `LICENSE_TEST_DIR` in the scratchpad, the TEST public key file mounted over `license_key.py` path: `curl` → `Host: evil.example` 403; add a plan; add a bar; pay → code verifies with the TEST key; Respaldar → the local bare remote has the commit; `docker compose logs` contain neither the fake token text nor `PRIVATE KEY`; `ss`/`docker port` shows the port bound to 127.0.0.1 only. Stop and remove the containers and the test image tag afterwards.
- [ ] Step 3: docs — Docker becomes the main way (token creation with scopes `repo` + `write:packages`, saving it with `chmod 600`, cloning `billar-licenses` over HTTPS, start/stop, the CLI through `docker compose run --rm licencias billar-license ...`, test mode); the Python way stays as "Sin Docker". Every command named must exist.
- [ ] Step 4: all three test suites ALL PASS; stage. Never run anything against the real `~/billar-licenses` or the real ghcr.io.
