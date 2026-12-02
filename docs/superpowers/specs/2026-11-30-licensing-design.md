# Licensing: signed licenses, paid periods, read-only, lock, renewal

Status: approved by CJ (2026-11-30); updated 2026-12-01 to the rules as built (trusted date, unreadable code, updater). Web + backend + updater; never `mobile/`.
Builds on `docs/PLAN-SAAS-AND-LICENSING.md` section 5 (option B: each bar runs
on its own PC) and on the bar auto-update (updater container, GHCR images).

## Why

The POS is becoming a product for other pool halls, sold as a paid period
(normally monthly). CJ needs each install to know whether it is paid, to warn,
then restrict, then lock an install that does not renew, and to get a renewal to
the bar without anyone reinstalling. Bola 8 is customer #1 and never expires,
but it also runs on a license so that a copy of its install is not a free,
unlicensed POS.

## Goals

1. Every install has a license signed by CJ's private key. The POS checks it
   itself, at start and periodically, with no internet.
2. The license says which install it is for and until when it is paid.
3. Unpaid installs go through fixed stages (below) and recover instantly when a
   valid newer license arrives.
4. CJ records payments (transfer, cash) and issues the next license with one
   command; it reaches online bars by itself overnight, and offline bars as a
   code pasted in Configuración or on the lock screen.
5. Bola 8 gets a license with no expiry.
6. Phase 2 (designed here, built later): card and OXXO payment inside the POS,
   which renews the license automatically.

## Non-goals

- Making the code impossible to copy (the owner is administrator of the PC; see
  the plan, section 5). This design makes unpaid use stop and copies costly.
- Compiling the Python (plan lock 4), CFDI invoicing, a customer web portal,
  pricing. Later work.
- Option A/C (cloud-hosted POS).

## Anti-goals (a failure even if it works)

- A paying bar is restricted or locked: by a bug, a clock problem, no internet,
  our server being down, or an update.
- A bar is restricted or locked in the middle of a shift.
- An owner loses access to their own data.
- Bola 8 is restricted on the night this ships.

## Approaches

- **A. Signed license checked on the bar's PC (chosen by CJ).** Works with no
  internet and with our side down. A copied install keeps working until its
  own date; copies are detected (phase 2), not stopped.
- B. POS asks our server daily. Rejected: a server or internet outage could lock
  paying bars.
- C. A plus a required check-in every 30 days. Not now; A becomes C later by
  adding one rule, if copies become a real problem.

## The license

A small JSON payload signed with **Ed25519**. Fields:

| Field | Meaning |
|---|---|
| `v` | Format version, `1` |
| `license_id` | Unique id of this license (uuid) |
| `bar_id` | Stable id of the customer (e.g. `bola8`) |
| `bar_name` | Shown on banners and the lock screen |
| `install_id` | The install it is valid for (below) |
| `plan` | Text, for later (e.g. `standard`) |
| `issued_at` | UTC timestamp |
| `paid_until` | Date (bar's local calendar). `null` = never expires (Bola 8) |
| `grace_days` | Default 14 |
| `readonly_days` | Default 30 |

- **License code** (what is pasted): `BPL1.` + base64url(payload JSON) + `.` +
  base64url(signature). Text, so it can be sent by WhatsApp or email.
- **Keys.** The private key lives only on CJ's Mac (and an offline backup CJ
  keeps). It is never in the repo, an image, or a bar. The **public key is in
  the backend code**. A newer license always replaces an older one for the same
  `install_id` (compare `issued_at`); an older or other-install code is refused
  with a clear message.
- **Install id.** Created once, at first backend start, as a uuid stored in the
  database (`settings` key `license.install_id`). Shown to the owner in
  Configuración → Licencia and on the lock screen, so the owner can send it to CJ.
  A copy of the database carries the same id; that is accepted in phase 1 (see
  "copies" below).

## Stages

`paid_until` is the last paid day. Each stage is computed from the license and
the trusted date (below):

| Stage | When | Who sees what | What works |
|---|---|---|---|
| **ok** | more than 14 days before `paid_until` | nothing | everything |
| **warning** | 14 days before → `paid_until` | owner: yellow banner "Tu licencia vence el …", "Pagar / pegar código" | everything |
| **grace** | `paid_until` + 1 → + `grace_days` | everyone: red banner "Licencia vencida: X días para pagar" | everything |
| **read-only** | next `readonly_days` | everyone: red banner | Tickets already open can get items, be charged and closed; reports; closing the drawer; Configuración. **Opening the drawer (a new day) and opening new tickets are refused** with a message to call the owner. |
| **locked** | after that | lock screen for everyone | Only: owner login, Configuración → Licencia (paste code, see install id), **download my data**, and in phase 2 "Pagar". Every other API call returns 403 `LICENSE_LOCKED`. |

- **Never mid-shift.** A stricter stage starts only when no cash session is
  open. If the drawer is open when the date is crossed, the bar keeps the earlier
  stage until the drawer is closed, **for at most 36 hours** after the stage was
  due (CJ, 2026-11-30); after that it applies even with the drawer open, so a bar
  cannot avoid the lock by never closing. (So read-only effectively means "you
  can finish tonight, you cannot start tomorrow".)
- **No license at all** (a new install, or Bola 8 the night this ships): an
  **activation period of 14 days** from the first time the backend saw "no
  license" (stored), shown to the owner as "Activa tu licencia: X días". Then
  read-only, then locked, as above. This is how Bola 8 gets its license without
  ever being restricted: CJ pastes or pushes it within those 14 days.
- **Recovery.** A valid newer license takes effect on the next request (the
  computed stage is cached at most 60 seconds). No restart, no reinstall.
- **Bola 8:** `paid_until: null` → always **ok**.

## Trusted date (clock turned back or set ahead)

As built after the final review (2026-12-01). Settings keys: `license.max_seen_at`
(trusted instant), `license.seen_wall_at` (wall clock at the last check),
`license.jump_from` / `license.jump_to` (a recorded jump ahead).

- **Trusted date.** At each check `max_seen_at` moves on by the wall time that
  passed since the last check (`now - seen_wall_at`, never negative), and is at
  least `now`. Ticket/cash-session timestamps are folded in only when no
  `max_seen_at` is stored or they are at most 24 h ahead of it.
- **Clock behind.** If the PC clock is more than **24 hours behind**
  `max_seen_at`, the stage is computed from `max_seen_at` **and** the owner sees
  "La fecha de esta computadora está atrasada; corrígela". Because the trusted
  date keeps pace with real time, turning the clock back (once, or a little
  every day) does not stop the countdown. Exception: on the first check after a
  flagged check, when the clock is back within 24 h, nothing is added, so fixing
  a wrong clock (even one reset to the year 2000) never pushes the trusted date
  ahead. Accepted cost: an owner who sets the clock more than 24 h back before
  every nightly shutdown loses the off-hours from the count (still flagged).
- **Clock set far ahead (glitch).** A check that is more than 24 h ahead records
  an anchor (`jump_from` = trusted date before, `jump_to` = now). If the clock is
  then put back near `jump_from`, the jump is forgiven: the trusted date becomes
  `max(now, jump_from + (time the jumped clock ran))`, with no warning. The
  anchor expires once the jumped clock has run 48 h; a second jump while it is
  live does not move it. A PC that was off for more than a day counts as such a
  jump and recovers by itself.
- With a cash session open, a stricter stage reached through a jump waits at
  most 36 h (never mid-shift).
- Normal drift (minutes) and time-zone changes do not trigger anything. Accepted
  cost: a clock that stays up to 24 h behind keeps that offset without a warning.
- **Recovery from a clock that was set ahead and left there** (CJ, 2026-11-30):
  applying a valid newer license resets `max_seen_at` to the later of now and the
  license's `issued_at` and deletes the anchor. Only CJ's signature can loosen
  the clock rule this way.
- **Stored code that cannot be read** (bad text, wrong signature, other install):
  counts as no license (activation, then read-only, then locked). An unexpected
  error (database down, a bug) never restricts: the last good result is used, or
  a permissive one.

## Where the check lives (backend)

- `app/services/license_svc.py`: verify a code (signature, `v`, `install_id`),
  store the current license (settings), compute the stage from the license,
  trusted date, open cash session, and the "first seen without license" date.
- **Enforcement on the server**, not in the browser: one Flask
  `before_request` hook that returns 403 with a code and Spanish/English
  message for refused calls:
  - read-only: `POST /cash/open` and opening a ticket (`POST /tickets`) → 403
    `LICENSE_READ_ONLY`.
  - locked: everything except the allow-list (auth login/refresh/me, venue,
    license endpoints, data export) → 403 `LICENSE_LOCKED`.
- **Endpoints** (`/api/v1/license`):
  - `GET` (any logged-in user): `{stage, days_left, bar_name, message_key}`;
    the owner also gets `install_id`, `paid_until`, `license_id`, clock warning.
  - `POST` (owner only, allowed even when locked): `{code}` → verify, store,
    return the new stage; audited (`LICENSE_APPLIED`). Wrong install / older /
    bad signature → 422 with a clear message.
  - `GET /api/v1/license/export` (owner only, allowed even when locked): a zip
    of CSV files, one per table, of the bar's data. Audited.
- The scheduler, Telegram bot and email reports are not changed in phase 1.
- (Claude's call) Always allowed, even when locked: `/api/v1/health` (Docker and
  the updater's health check use it).
- (Claude's call) `PUT /api/v1/settings/<key>` refuses `license.*` keys; the
  license is changed only through `POST /api/v1/license`.
- (Claude's call) Every route that creates a ticket is covered in read-only, not
  only `POST /tickets`: staff orders, the waiting list, moving items to a new
  ticket. Today `POST /tickets` already needs an open drawer and the drawer can't
  close with open tickets, so in read-only no ticket can be open at all.

## Screens (web; es + en)

- **Banner** at the top of every page for the stages above (owner-only for
  warning and activation; everyone from grace on), linking to Configuración →
  Licencia for the owner.
- **Configuración → Licencia** (owner only): bar name, stage, paid until, install
  id (with a copy button), "pegar código" box, and "Descargar mis datos".
- **Lock screen** (locked stage, any page): bar name, "Licencia vencida", what to
  do ("paga a … y pega aquí tu código"), the install id, and for the owner the
  paste box and "Descargar mis datos". Non-owners see only "Habla con el dueño".
- Refused actions (opening the drawer or a ticket in read-only) show the
  server's message in the existing toast.

## Delivery of new licenses

- **Pasted code:** owner pastes it in Configuración → Licencia or on the lock
  screen.
- **Overnight, through the updater** (online bars): the updater already logs in
  to GHCR and pulls images. Each night it also pulls
  `billar-pos-license:<install_id>` (a tiny image holding one file, the code)
  and applies it with `flask license-apply` through `docker compose exec` every
  night (as built: always, not only when it differs, so a license lost in a
  database restore comes back; applying the same code again is a no-op). Slack is
  told once per bad code. A missing image is normal (no license published yet) and is not an
  error. Applying a license never restarts anything.
- The updater learns its install id from the backend (`flask license-info` or
  the database), not from `.env`.

## CJ's license tool (phase 1, on CJ's Mac)

`scripts/license/billar-license` (Python, no server):

- `keygen` (once): creates the Ed25519 key pair; prints the public key to paste
  into the backend; the private key file stays outside the repo
  (`~/.billar-license/private.pem`, permissions 600).
- `bar add <bar_id> --name "…" --install-id <uuid> [--perpetual]`
- `paid <bar_id> --months N --method transfer|cash|card|oxxo [--note …]`:
  extends `paid_until` by N months from the later of today and the current
  `paid_until`, records the payment, issues the license, publishes it (below),
  and prints the code to send.
- `issue <bar_id>`: re-issue the current license (e.g. after a reinstall gave a
  new install id: `bar set-install <bar_id> <uuid>` first).
- `list`: bars, paid until, stage, last payment.
- **Registry** (customers, payments, issued licenses; never the private key):
  a JSON file in a **private** GitHub repository CJ creates
  (`cj-castro/billar-licenses`), so it is backed up and not in the public repo.
- **Publish:** builds `ghcr.io/cj-castro/billar-pos-license:<install_id>` (FROM
  scratch + the code file) and pushes it with CJ's own Docker login.

## Private images and repository

- For any of this to matter, the images the bars pull must be **private**, so a
  stranger cannot pull and run them, and ideally the repository too, so the check
  cannot be read and removed. CJ changes this on GitHub; each bar's updater
  already logs in with its own token (`GHCR_USER`/`GHCR_TOKEN` in `.env`).
- Costs and limits to check before switching (CJ decides): GitHub Free counts
  private package storage and Actions minutes against small free quotas; branch
  protection on a private repo needs a paid plan.
- The public key in the backend is safe to be public; the private key never is.
- Today every bar's updater logs in with a `read:packages` token from CJ's own
  GitHub account. It can download every image CJ has, including other bars'
  license images (harmless: a license only works on its own install id). A
  customer could share that token; making images private does not stop that.
  Per-customer access needs a registry that supports it (phase 2 decision).

## Factory template (Claude's call)

`scripts/deploy/New-FactoryTemplate.ps1` builds new bars' starting database from
a copy of Bola 8's. It must drop every `license.*` setting, so a new bar starts
with no license and its own new install id, never Bola 8's.

## Copies (phase 1 vs 2)

- Phase 1: a copied install (same database, same install id) works until its
  license date, then needs a license CJ will not issue. Not detected.
- **Bola 8 accepted risk** (CJ, 2026-11-30): Bola 8's license never expires, so
  a copy of Bola 8's database (e.g. an updater backup) is a working POS that
  never expires. Accepted for phase 1: those copies exist only on CJ's and Bola
  8's machines, and the factory template drops the license. Phase 2 may tie
  licenses to the machine.
- Phase 2: the nightly check-in (license id, install id, a per-machine random id
  the updater stores outside the database, version) lets the server alert CJ
  in Slack when one license reports from two machines.

## Phase 2 (outline, separate design before building)

- A small cloud service: bars, paid-until, payments, issuing (it holds a
  signing key), check-ins, duplicate alerts, and a "mark paid" page for
  transfers and cash that replaces the Mac tool.
- "Pagar mi licencia" in Configuración and on the lock screen: card or OXXO via
  a provider (Stripe or Mercado Pago, both support both; compare fees and CFDI
  options). On the provider's confirmation the service extends `paid_until`,
  issues the license, and the bar gets it by the updater or the POS fetching it.
- OXXO confirms in 1–3 days; the grace period covers it.

## Rollout

1. Ship the license check with the 14-day activation period. Bola 8 updates and
   sees "Activa tu licencia" for the owner only.
2. CJ runs `keygen` and the public key goes into the backend **before** step 1
   ships (the release must contain the real public key). The install id only
   exists after the release first starts, so after the update CJ reads Bola 8's
   install id, adds Bola 8 with `--perpetual`, and pastes or publishes its
   license within the 14 days. Until then only the owner sees "Activa tu
   licencia"; staff see nothing. Bola 8 then shows **ok**.
3. CJ makes images (and the repo) private when ready; nothing in the POS
   depends on the order of 2 and 3.

## Tests (plain scripts, `ci_suite.txt`)

- Verify: good code accepted; bad signature, other install id, older license,
  unknown `v`, malformed text refused with the right error.
- Stages at each boundary day (ok/warning/grace/read-only/locked), with and
  without an open cash session (stricter stage waits until it closes).
- No license: activation days counted from first-seen; then read-only, locked.
- Perpetual license is always ok, whatever the date.
- Clock turned back > 24 h → stage computed from `max_seen_at`, warning set;
  small drift ignored; the trusted date keeps moving while the clock is wrong;
  a clock set ahead and put back is forgiven; daily clock games (jump ahead and
  back, or 23 h back each day) do not stop the countdown; applying a newer
  license resets `max_seen_at`.
- Drawer held open: the stricter stage waits, but applies once 36 h have passed.
- Enforcement: read-only refuses `POST /cash/open` and `POST /tickets` but allows
  items on an open ticket, closing it and closing the drawer; locked refuses all
  but the allow-list; a newer license unlocks within 60 s without restart.
- Export returns every table, owner only, works while locked.
- Updater: applies a published license; missing license image is not an error;
  never restarts containers for a license.
- The license tool: `paid` extends from the later of today/current date; issued
  codes verify with the backend's verifier (shared test vector).

## Decisions CJ needs to make (not blocking the design)

1. When to make the images and the repository private, given GitHub plan costs.
2. The text on the lock screen: who to pay, and how (bank details, phone).
3. Default lengths: warning 14, grace 14, read-only 30, activation 14 days.
