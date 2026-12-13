# Register a safe pickup (colecta) from Telegram

Status: approved by CJ, 2026-12-12.

## Why

An owner collects cash and wants to record it from a phone, at once or later,
without opening the POS.

## Approaches

| Approach | Trade-off | Decision |
|---|---|---|
| A. Telegram accounts listed in the server's `.env` | No database change and no new screen. Adding a person means editing `.env` and restarting the bot. | **Chosen for now** |
| B. POS user and password typed in the chat | Leaves the password in the chat. | Rejected |
| C. Link each account in the POS with a one-time code | Best for other venues. Needs a migration and a web screen. | Later, separate spec |

## Configuration

`COLECTA_USERS` in `.env`: a comma-separated list of
`<telegram_id>:<pos_username>`, one entry per person who may collect.
It is passed to `telegram-bot` in `docker-compose.yml` and in
`release/docker-compose.bar.template.yml`.

If it is empty or an entry is malformed, the bot still starts and every other
command still works. The bad entry is ignored and logged. This matters because
the bar updater rolls a release back when the bot is not running.

## Commands

`/miid` answers anyone with their own Telegram ID, for the setup step.

`/colecta <monto> [cuando] [nota]`, in a private chat only:

| Input | Meaning |
|---|---|
| `/colecta <monto>` | collected when the message was sent |
| `/colecta <monto> turno noche` | the same, with a note |
| `/colecta <monto> 23:00` | today at 23:00 |
| `/colecta <monto> ayer 23:00` | yesterday at 23:00 |
| `/colecta <monto> 05/12 23:00` | that day (day/month) at 23:00 |

- Times are bar time.
- A date needs a time. A time in the future is rejected, and so is a time more
  than 7 days old.
- The amount is positive, with at most two decimals. It is converted to integer
  cents without floats. An ambiguous amount such as `1,50` is rejected.

The bot shows the amount, the time, the note and the POS name, with
**Confirmar** and **Cancelar** buttons. Nothing is saved before Confirmar.

- One question saves at most one pickup, even if the button is pressed twice.
- Only the person who asked can confirm it.
- The question expires after 10 minutes, or when the bot restarts.

## What is saved

One row in `safe_collections`:

- `amount_cents`: the confirmed amount.
- `collected_by`: the POS user of that Telegram account. The user must be an
  active ADMIN at the moment of saving, or the pickup is refused.
- `created_at`: the stated time, or the time the message was sent.
- `notes`: the note plus `(Telegram)`. A back-dated pickup also records when it
  was really sent.

The pickup appears on the Colectas page. Mistakes are deleted there, as today.
No shift's expected cash changes: the close screen and the drawer report do not
subtract pickups.

After saving, the bot tells the other listed people and `ADMIN_CHAT_ID` who
registered it, the amount and the time. A failed alert does not undo the pickup.
Telegram delivers an alert only to someone who has started the bot.

## Access to the other commands

Today only `/report` checks the sender. All existing commands will answer only
when the sender is listed in `COLECTA_USERS`, or the sender or chat is
`ADMIN_CHAT_ID`. Everyone else gets "No autorizado". Scheduled reports do not
change.

## Not in scope

Linking accounts from the POS, remote access, editing or deleting a pickup from
Telegram, any change to the web app, the backend API, the database or mobile.

## For the builder

- Put the parsing, permission and time rules in a module that does not import
  the Telegram library, so a plain script in `backend/tests` can test it. Add
  that test to `ci_suite.txt`.
- The bot's `Dockerfile` copies only `bot.py` today; it must copy the new module.
- Bot messages for this feature are in Spanish.
- The PR must call out that this touches the safe and the release compose file.

## Setup at the bar (CJ)

1. After the release is installed, each person opens the bot, presses Start and
   sends `/miid`.
2. Add `COLECTA_USERS` to the bar's `.env`.
3. Recreate the `telegram-bot` container, register one small test pickup and
   delete it on the Colectas page.
