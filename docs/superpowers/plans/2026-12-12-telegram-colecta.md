# Telegram Colecta Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A listed person registers a safe pickup by sending `/colecta` to the Telegram bot and pressing Confirmar.

**Architecture:** All rules (parsing, permission, pending confirmations, the database insert) go in a new `telegram-bot/colecta.py` that does not import the Telegram library. `bot.py` only connects handlers to it. No migration, no backend or web change.

**Tech Stack:** Python 3.11, python-telegram-bot 20.7, SQLAlchemy 2.0.23, PostgreSQL.

**Spec:** `docs/superpowers/specs/2026-12-12-telegram-colecta-design.md`

## Global Constraints

- Work on branch `feat/telegram-colecta` created from `origin/main`. Local `main` holds unreleased waiting-list commits that must not enter this PR.
- Commit or push only when CJ asks.
- Money is integer cents. No floats.
- Tests are plain scripts (`python -m tests.<name>`) that print PASS/FAIL and exit non-zero. No pytest.
- Bot messages for this feature are in Spanish. Times are bar time (`BAR_TZ`).
- `COLECTA_USERS` = comma-separated `<telegram_id>:<pos_username>`. Empty or malformed must never stop the bot.
- Back-date limit: 7 days. Confirmation lifetime: 10 minutes.
- Do not change `mobile/`. Do not weaken an existing test.
- Public repo: no real amounts, IDs, host names or account names in code, tests or docs.

## Review Focus

- An edited Telegram message that contains `/colecta`: ignored, not a second pickup and not a crash (Task 3).
- Confirmar pressed after the bot restarted: "expired", nothing saved (Task 3).
- The database fails at Confirmar: the person is told to check the Colectas page before repeating (Task 3).
- `/colecta` in a group chat by a listed person: refused (Task 1).
- A phone capitalises `Ayer`, or the amount has `$`: accepted (Task 1).

---

### Task 1: Pickup rules

**Files:**
- Create: `telegram-bot/colecta.py`, `backend/tests/test_telegram_colecta.py`
- Modify: `backend/tests/ci_suite.txt` (add `test_telegram_colecta`)

**Interfaces (produces):**

```python
class ColectaError(Exception): ...          # str(e) is the Spanish message shown to the user

@dataclass(frozen=True)
class Pickup:
    amount_cents: int
    collected_at: datetime                  # aware
    note: str | None
    back_dated: bool                        # True when the person typed a time
    sent_at: datetime                       # aware

def parse_users(raw: str | None) -> tuple[dict[int, str], list[str]]   # (valid, bad entries)
def parse_amount_cents(value: str) -> int
def parse_command(args: list[str], sent_at: datetime, tz) -> Pickup
def may_run(command: str, user_id: int, chat_id: int, admin_chat_id: str, users: dict) -> bool
def recipients(users: dict, admin_chat_id: str, actor_id: int) -> list[int]
def build_notes(pickup: Pickup, tz) -> str
def format_money(cents: int) -> str
class PendingStore:
    def add(self, user_id: int, pickup: Pickup, now: datetime) -> str    # short token
    def take(self, token: str, user_id: int, now: datetime) -> Pickup    # removes it; raises ColectaError
```

Rules the signatures do not show:

- Amount: `^\$?(\d{1,3}(,\d{3})+|\d+)(\.\d{1,2})?$`, converted with `Decimal`, range 1 to 2147483647 cents.
- After the amount, only the leading words are read as a time: `HH:MM` (also `H:MM`), `ayer HH:MM`, `DD/MM HH:MM`. The rest is the note. `ayer` or `DD/MM` without a time, or an impossible date or time, is an error.
- `DD/MM` means this year. If that is in the future, use the previous year when it is within 7 days; otherwise report a future time.
- `may_run`: `miid` is always allowed. `colecta` needs a listed `user_id` and `chat_id == user_id` (private chat). Every other command allows a listed user, or `user_id` or `chat_id` equal to `admin_chat_id`.
- `recipients`: listed ids plus `admin_chat_id`, without duplicates and without the actor.
- `take` with another person's `user_id` raises and does not consume the question.

- [ ] **Step 1: Write the failing test.** Use the `check(label, cond, detail)` style of `backend/tests/test_purchase_forecast.py`. Add `telegram-bot/` to `sys.path` from `Path(__file__).resolve().parents[2]`. Fixed values: `TZ = ZoneInfo('America/Mexico_City')`, `SENT = datetime(2026, 1, 15, 9, 30, tzinfo=TZ)`, `USERS = {111: 'owner1', 222: 'owner2'}`, admin chat `'999'`.

```python
# amounts
assert parse_amount_cents('15') == 1500
assert parse_amount_cents('$1,234.5') == 123450
for bad in ('0', '-5', '1,50', '1.234', 'abc', '', '99999999999'): raises(parse_amount_cents, bad)
# time and note
p = parse_command(['10'], SENT, TZ);                  assert (p.collected_at, p.note, p.back_dated) == (SENT, None, False)
p = parse_command(['10', '2', 'turnos'], SENT, TZ);   assert p.note == '2 turnos' and not p.back_dated
p = parse_command(['10', '8:00', 'x'], SENT, TZ);     assert p.collected_at == datetime(2026, 1, 15, 8, 0, tzinfo=TZ) and p.back_dated
p = parse_command(['10', 'Ayer', '23:00'], SENT, TZ); assert p.collected_at == datetime(2026, 1, 14, 23, 0, tzinfo=TZ)
p = parse_command(['10', '10/01', '23:00'], SENT, TZ); assert p.collected_at == datetime(2026, 1, 10, 23, 0, tzinfo=TZ)
p = parse_command(['10', '31/12', '23:00'], datetime(2026, 1, 2, 9, 0, tzinfo=TZ), TZ); assert p.collected_at.year == 2025
for bad in ([], ['10', '23:00'], ['10', 'ayer'], ['10', '10/01'], ['10', '25:00'],
            ['10', '31/02', '10:00'], ['10', '01/01', '10:00']):   # 23:00 is in the future; 01/01 is over 7 days
    raises(parse_command, bad, SENT, TZ)
# configuration
assert parse_users(None) == ({}, [])
assert parse_users(' 111:owner1 , bad, 222: owner2,x:y ') == (USERS, ['bad', 'x:y'])
# permission
assert may_run('miid', 5, 5, '999', USERS)
assert may_run('colecta', 111, 111, '999', USERS)
assert not may_run('colecta', 111, -100, '999', USERS)      # group chat
assert not may_run('colecta', 999, 999, '999', USERS)       # admin chat but not listed
assert may_run('daily', 999, 999, '999', USERS) and may_run('daily', 5, 999, '999', USERS)
assert not may_run('daily', 5, 5, '999', USERS)
assert recipients(USERS, '999', 111) == [222, 999]
assert recipients(USERS, '222', 111) == [222]
# notes, money
assert build_notes(parse_command(['10'], SENT, TZ), TZ) == '(Telegram)'
assert build_notes(parse_command(['10', 'ayer', '23:00', 'noche'], SENT, TZ), TZ) == 'noche (Telegram, registrada 15/01 09:30)'
assert format_money(123450) == '$1,234.50'
# pending
s = PendingStore(); t = s.add(111, p, SENT)
raises(s.take, t, 222, SENT)                      # not the asker
assert s.take(t, 111, SENT) == p
raises(s.take, t, 111, SENT)                      # second press
raises(s.take, s.add(111, p, SENT), 111, SENT + timedelta(minutes=11))
```

- [ ] **Step 2:** `cd backend && python -m tests.test_telegram_colecta`. Expected: fails to import `colecta`.
- [ ] **Step 3:** Implement the interfaces in `telegram-bot/colecta.py` (standard library only at this point). Add the module to `ci_suite.txt`.
- [ ] **Step 4:** Run Step 2 again. Expected: every line PASS, exit 0.

### Task 2: Save the pickup

**Files:**
- Modify: `telegram-bot/colecta.py`, `backend/tests/test_telegram_colecta.py`

**Interfaces (produces):**

```python
def admin_name(engine, username: str) -> str | None             # name of the active ADMIN
def save_pickup(engine, pickup: Pickup, username: str, tz) -> tuple[str, str]   # (row id, admin name)
```

`save_pickup` is one `INSERT INTO safe_collections ... SELECT ... FROM users WHERE username = :u AND role = 'ADMIN' AND is_active RETURNING id` in one transaction, so the admin check and the insert cannot separate. No row means `ColectaError`.

- [ ] **Step 1: Add the failing database checks** behind the scratch-database guard of `test_purchase_forecast.py`, with a test-made ADMIN user (delete the rows it creates at the end):

```python
row_id, name = save_pickup(engine, back_dated_pickup, 'colecta_admin', TZ)
# the row: amount_cents == 1000, collected_by == that user's id, created_at == pickup.collected_at,
#          notes == 'noche (Telegram, registrada 15/01 09:30)'
for who in ('colecta_waiter', 'colecta_inactive_admin', 'nobody'): raises(save_pickup, engine, pickup, who, TZ)
# and the row count did not change for any of the three
assert admin_name(engine, 'colecta_waiter') is None
```

Also check through the API (`GET /api/v1/safe?from=2026-01-14&to=2026-01-14` with an admin token) that the back-dated row is listed for that day.

- [ ] **Step 2:** Run the test against a scratch database. Expected: FAIL, `save_pickup` not defined.
- [ ] **Step 3:** Implement the two functions with `sqlalchemy.text`.
- [ ] **Step 4:** Run again. Expected: all PASS.

### Task 3: Connect the bot

**Files:**
- Modify: `telegram-bot/bot.py`, `telegram-bot/Dockerfile` (`COPY bot.py colecta.py ./`)
- Test: `backend/tests/test_telegram_colecta.py`, plus a throwaway smoke script outside the repo

**Interfaces (consumes):** everything from Tasks 1 and 2.

Behaviour:

- At start: read `COLECTA_USERS` with `parse_users`, log each bad entry.
- Access guard: a `MessageHandler(filters.COMMAND, ...)` in handler group `-1` calls `may_run`; when refused it replies `No autorizado.` and raises `ApplicationHandlerStop`. Remove the separate check in `full_report`.
- `/miid` replies `Tu ID de Telegram es <id>`.
- `/colecta` registers with `filters=filters.UpdateType.MESSAGE` (edited messages are ignored). It uses `update.message.date` as `sent_at`, checks `admin_name`, and asks with two inline buttons, `✅ Confirmar` (`colecta:ok:<token>`) and `✖ Cancelar` (`colecta:no:<token>`). The question shows amount, date and time, note and the POS name. With no arguments it replies with the usage line.
- The callback handler answers the query, calls `take` then (for `ok`) `save_pickup`, and edits the question: `🔐 Colecta registrada: <amount> — <name>, <DD/MM HH:MM>` or `Cancelado.`
- A `ColectaError` shows its text. Any other error is logged and shows `⚠️ No pude confirmar el registro. Revisa la página de Colectas antes de enviarlo otra vez.`
- After saving, send the registered line to each of `recipients(...)`; log and ignore a failed send.
- Add `/colecta` and `/miid` to the `/start` help.

- [ ] **Step 1: Add the failing checks** to the test:

```python
dockerfile = (ROOT / 'telegram-bot' / 'Dockerfile').read_text()
assert 'colecta.py' in dockerfile
compile((ROOT / 'telegram-bot' / 'bot.py').read_text(), 'bot.py', 'exec')
assert "CommandHandler(\"colecta\"" in bot_source and 'filters.UpdateType.MESSAGE' in bot_source
```

- [ ] **Step 2:** Run. Expected: FAIL on the Dockerfile and handler checks.
- [ ] **Step 3:** Make the changes above.
- [ ] **Step 4:** Run. Expected: all PASS.
- [ ] **Step 5: Smoke test the real handlers.** `docker build -t colecta-smoke telegram-bot`, then run in that image a script from the scratchpad that imports `bot` with dummy `TELEGRAM_TOKEN`, a scratch `DATABASE_URL`, fake update and context objects, and checks: question then Confirmar saves one row; second press saves none; unknown token (as after a restart) says expired; a database error shows the "Revisa la página de Colectas" text; a stranger's `/daily` gets `No autorizado.`; a failing alert does not raise. Record the output for the PR.

### Task 4: Configuration and setup notes

**Files:**
- Modify: `docker-compose.yml` and `release/docker-compose.bar.template.yml` (`telegram-bot` environment: `COLECTA_USERS: ${COLECTA_USERS:-}`)
- Modify: `release/test_make_release.py` (add `"COLECTA_USERS"` to `OPTIONAL_KEYS`)
- Modify: `docs/DEPLOY-BAR-AUTO-UPDATE-SETUP.md` (short section "Telegram: who can register a colecta")

The section says: each person opens the bot, presses Start and sends `/miid`; add `COLECTA_USERS=<id>:<username>,...` to `.env`; apply with `docker compose -f docker-compose.bar.yml up -d telegram-bot` (a plain restart does not read `.env`); register a small test pickup and delete it on the Colectas page.

- [ ] **Step 1:** Add the key to `OPTIONAL_KEYS` and the line to the template only. Run `python3 release/test_make_release.py`. Expected: PASS.
- [ ] **Step 2:** Add the line to `docker-compose.yml`, run again. Expected: PASS (the two files agree).
- [ ] **Step 3:** Write the setup section.
- [ ] **Step 4: Full verification.** Run `scripts/ci/run_backend_tests.sh` on an empty scratch database, `python3 release/test_make_release.py`, and `docker build telegram-bot`. Expected: all pass. Frontend and mobile are untouched.
- [ ] **Step 5:** Review the diff, then tell CJ. The PR, when he asks for it, links the spec and calls out: writes to the safe, changes the release compose file, and restricts all bot commands.
