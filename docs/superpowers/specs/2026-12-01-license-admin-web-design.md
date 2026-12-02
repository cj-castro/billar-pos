# License admin page on CJ's Mac (customers, payments, codes)

Status: draft for CJ's approval (2026-12-01). Builds on the licensing feature
(`docs/superpowers/specs/2026-11-30-licensing-design.md`, branch feat/licensing),
which must be merged first. Never touch `mobile/`. Nothing changes in the POS.

## Why

CJ sells the POS to other pool halls and charges each one monthly. Today he
manages customers with the `billar-license` command-line tool and a JSON file. He
wants a page where he sees all his customers at a glance, registers a payment,
and gets the new license code, without typing commands. One user: CJ.

## Decisions CJ made

- **Runs on CJ's Mac only** (option A). The private key stays where it is
  (`~/.billar-license/private.pem`). Opened with `billar-license web`; it serves
  on 127.0.0.1 only and stops when the command stops. An online version is a
  phase 2 topic (card/OXXO payments, bar check-in) and is not built now.
- **Built as a small Flask app inside the license tool** (option 1), with
  server-rendered pages and a SQLite database file. No React, no Node, no build.
- **Screens** as CJ approved them (sketches below): customer list, customer page,
  register payment, new bar (with "Sin vencimiento" for bars like Bola 8),
  re-send code.

## Goals

1. **Customer list** (home page). One row per bar: name, "Pagado hasta" (or "sin
   vencimiento"), state (ok / vence pronto / gracia / solo lectura / bloqueado / sin
   licencia, computed with `license_core.compute_stage` for today), last payment
   (date, method, amount). Bars that need attention first: bloqueado, solo lectura,
   gracia, vence pronto, sin licencia; then ok by due date; then perpetual.
   Archived bars hidden behind a "Ver archivados" link.
   ```
   Licencias                                         [+ Nuevo bar]
   Bar               Pagado hasta   Estado         Último pago
   Billar Juárez     2026-12-07     ● vence pronto 7 nov · cash · $1,500
   El Cometa         2027-01-15     ● ok           15 dic · transfer · $1,500
   Bola 8 Pool Club  sin venc.      ● ok           —
   ```
2. **Customer page.** Name, contact name, phone, install ID, plan, paid until,
   notes; payment history (date, months, method, amount, note); codes issued (date,
   paid until, published yes/no, Copiar). Buttons: Registrar pago, Reenviar código,
   Editar datos, Cambiar install ID, Archivar / Reactivar.
3. **New bar.** Short id (slug, e.g. `elcometa`), name, contact name, phone,
   install ID (validated as today: lowercase UUID), plan (default `standard`),
   "Sin vencimiento". With "Sin vencimiento", the license is created at once.
4. **Register payment.** Months (default 1), method (transfer, cash, card, oxxo),
   amount in pesos (stored as integer cents), note. Saving does what `paid` does
   today, in this order: save the payment and the new paid-until date; sign the code;
   check it against the POS's public keys; save the code; publish it. Paid-until rule
   unchanged (`new_paid_until`: an early payment extends from the current due date).
5. **Code result screen** after any new code: the code, "Pagado hasta", Copiar,
   publish status, and a **WhatsApp** button that opens
   `https://wa.me/<phone>?text=<message>` with the bar name, the code and the paid-until
   date typed in (Spanish). Without a phone the button is hidden.
6. **Re-send code** signs a fresh code with the current paid-until (for a reinstall,
   a clock problem or a lost code). No payment is recorded.
7. **Publish** keeps today's behaviour (`docker build` + `docker push` of
   `ghcr.io/cj-castro/billar-pos-license:<install_id>`). A failure never loses the
   code: the code is shown, the license is marked "no publicado", and a "Publicar"
   button retries.
8. **Backup.** The database file lives in `~/billar-licenses/` (CJ's private git
   repository). After every change, the page shows "Cambios sin respaldar" and a
   "Respaldar" button that runs `git add`, `git commit`, `git push` in that folder and
   shows the result. After each change the tool also writes a readable JSON export
   (`registry-export.json`) next to the database, so git diffs stay readable.
9. **The command-line tool keeps working** on the same database: `bar add`,
   `bar set-install`, `paid`, `issue`, `publish`, `list` behave as documented in
   `docs/DEPLOY-LICENSING.md`. `keygen` stays command-line only.

## Data and edge cases (from the builder check)

- **Source of truth: the SQLite file** `~/billar-licenses/licenses.db`
  (`BILLAR_LICENSE_DB` overrides it). `registry-export.json` is output only, never
  read back. Both files are committed by "Respaldar". Restoring = checking out an
  older `licenses.db` from git.
- **No old data to move.** CJ has no `registry.json` yet (checked 2026-12-01), so
  the CLI switches from JSON to the database directly and `BILLAR_LICENSE_REGISTRY`
  goes away; the CLI tests move to `BILLAR_LICENSE_DB`. Claude's call, as insurance:
  if a `registry.json` exists and no database does, the tool imports it once (missing
  new fields left empty) and renames the file to `registry.json.imported`.
- **"Editar datos"** changes name, contact name, phone, notes and plan. It can also
  switch "Sin vencimiento" on or off, after a confirm (Claude's call). Switching it
  off leaves the bar with no license until a payment is registered (today's rule:
  no code without a paid-until date). The bar id and install ID are not edited
  here (install ID has its own button, which reminds to re-send the code).
- **CLI gets the new fields as options** (Claude's call): `paid --amount 1500`,
  `bar add --contact "..." --phone "..."`. Amount is optional (empty shows "—").
- **Payment saved, code not signed** (signing or the key check failed): the bar shows
  a red "pago sin código" marker in the list and on its page, with a button
  "Emitir código". The state column keeps showing what the bar really has (computed
  from its latest code) (Claude's call).
- **Archived bars** cannot get payments or codes until reactivated (Claude's call).

## Non-goals

- An online version, logins, other users.
- Payments by card or OXXO collected online (phase 2).
- Changing the license format, the POS, or the updater.
- Reports beyond the list and per-bar history (no income charts in v1).
- English UI: CJ's own tool, Spanish only (the CLI is Spanish already).

## Anti-goals

- The private key is ever shown, copied into the database, logged, or sent anywhere.
- Another website open in CJ's browser can make the page register a payment or sign
  a code (cross-site request), or the page is reachable from another computer.
- A payment is recorded but its code is lost, or a code is shown that the POS
  would reject.

## Constraints

- Python 3 on CJ's Mac, `cryptography==43.0.3` (pinned, as today) plus Flask
  (pin a current version) in `scripts/license/requirements.txt`. CJ's system Python
  has no Flask: the runbook switches to the virtual environment
  (`~/.billar-license-venv`) for the tool.
- Signing and verifying only through `backend/app/services/license_core.py`
  (loaded by path, as today). Every code is checked against the POS's
  `license_key.PUBLIC_KEYS` before it is saved or shown (today's rule).
- Security of the local server: bind 127.0.0.1 only; reject requests whose `Host`
  header is not `127.0.0.1:<port>` or `localhost:<port>`; every POST carries a
  per-run secret token (CSRF); the start command prints the URL and opens the browser.
- Money in integer cents; shown as `$1,500` (MXN).
- Dates: "today" is CJ's Mac local date (as the CLI does today); `BILLAR_LICENSE_TODAY`
  stays as a test hook. `BILLAR_LICENSE_DB` overrides the database path for tests.
- SQLite writes in a transaction; the payment and its license are saved together
  except that publishing happens after the commit (a publish failure leaves a saved,
  unpublished license).
- Tests: plain scripts (no pytest), like `scripts/license/test_billar_license.py`:
  Flask test client, a temp database, the test key from
  `backend/tests/fixtures/license_test_vectors.json`, a fake `docker`. Not in CI
  (same as the tool tests today).

## Approaches considered

- **1. Flask app inside the license tool (chosen).** Same Python, same signing
  code, SQLite, server-rendered pages. Smallest; no build step.
- 2. React page like the POS plus a Flask API. Matches the POS look but about twice
  the code, plus Node and a build. Rejected: one user, local tool.
- Rejected outright: an admin section inside the POS. The POS runs on every bar's
  PC; the private key must never be there.
- Where it runs: **A. CJ's Mac (chosen)**; B. an online server (key on the server,
  hosting cost and upkeep; deferred to phase 2).

## Left to the builder

- File layout under `scripts/license/` (e.g. a small package for the store,
  signing and web parts, with `billar-license` as a thin CLI over it), template
  structure, styling (a small local stylesheet; no CDN, so the page works offline).
- Port (fixed default, e.g. 8765, with `--port`).
- Database schema details (tables for bars, payments, licenses as listed above).
- Phone format for WhatsApp (Mexican numbers: add `52` when 10 digits are given).

## Addendum (2026-12-01, after CJ tried the page): plans and Docker

CJ's decisions: plans set **only the period and the price** (no POS features, nothing
changes in the POS); the page runs **in Docker** instead of a Python setup on the Mac.

### Plans

- New **"Planes"** screen: list, add, edit, deactivate. A plan has a name (unique,
  e.g. "Mensual"), months it covers (1-36) and a price (integer cents). A plan in use
  cannot be deleted, only deactivated (hidden from the drop-downs, kept in history).
  No plans are created for CJ; the page asks him to create one when there are none.
- **Bars** get a plan from a drop-down of active plans (new bar and "Editar datos").
  A "Sin vencimiento" bar needs no plan. The old free-text plan field goes away.
- **Registrar pago**: plan drop-down (default: the bar's plan) and "Cantidad" (how many
  periods, default 1). Months = plan months × cantidad (max 36, as today). The amount is
  filled with price × cantidad and stays editable (discounts). Each payment stores the
  plan and the amount actually charged.
- The license code's `plan` field carries the plan name (the POS does not use it).
- **CLI**: `plan add <name> --months N --price X`, `plan list`; `bar add --plan <name>`;
  `paid <bar>` uses the bar's plan when `--months` is not given (`--plan` and
  `--quantity` to choose; `--amount` overrides the price).
- Claude's call: the install-ID field ignores spaces, quotes and trailing punctuation
  around a pasted ID (CJ's first try failed on a copied trailing ".").

### Docker

- `scripts/license/Dockerfile` (build context: the repo root, so it can copy
  `backend/app/services/license_core.py` and `license_key.py`) with Python, the
  pinned requirements, git and the Docker CLI. `scripts/license/docker-compose.yml`
  runs it:
  - port published only on the Mac's loopback: `127.0.0.1:8765:8765` (the page binds
    0.0.0.0 inside the container; a new `--host` option, default 127.0.0.1; the Host
    allow-list is unchanged);
  - `~/.billar-license` mounted **read-only** (private key + GitHub token file);
  - `~/billar-licenses` mounted read-write (database, export, git clone);
  - the Docker socket, so "Publicar" can build and push the license images;
  - `TZ=America/Mexico_City` so "today" and paid-until dates match the Mac;
  - `git config --global --add safe.directory /data` in the image (the mounted clone
    belongs to the Mac user).
- **One GitHub token** (scopes: `repo` for the private `billar-licenses` repo and
  `write:packages`) saved by CJ in `~/.billar-license/github-token` (mode 600). At start
  the container logs in to ghcr.io with it (inside the container only) and uses it as
  the git credential for `https://github.com/` pushes. CJ's Mac has no SSH key, so the
  licenses repo is cloned over HTTPS. The token is never printed, logged or exported.
- Start: `docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml up --build`
  (Ctrl+C stops it) and open `http://127.0.0.1:8765`. The CLI runs through the same
  service: `docker compose ... run --rm licencias billar-license list`. `keygen` is not
  run in the container (the key folder is read-only there); CJ's key already exists.
- The Python-on-the-Mac way keeps working (same code) but the docs lead with Docker.
- A test mode for CJ's trial: same compose with a throwaway data folder, a fake publish
  and a local fake git remote.
