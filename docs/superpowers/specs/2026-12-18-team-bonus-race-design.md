# Design: "Meta de la semana" — the team bonus race screen

**Status:** approved by CJ on 2026-12-18 ("Build it" on the mockup). Questions 2 and 3 below were built as assumed; CJ can still change them in review.
**High-risk area:** none. Read-only reports plus new settings keys; no change to
tickets, payments, cash sessions or billing.

---

## 1. Why

The bar is starting a weekly team bonus: when the week's sales pass a goal, the
staff earn a share of the sales above it. Today the staff only learn how the week
went after it ends. CJ wants them to see, during the shift, how close they are,
in a way that is fun to look at: the week's sales on top, the week's tips below
it, and a horse or race car running toward a finish line.

**Goal:** any logged-in staff member can open one screen that shows, live, the
week's sales, the week's tips, how far the team is from the goal and what the
bonus is worth so far.

## 2. What the screen shows (top to bottom)

1. **Title and week:** "Meta de la semana", with the business week shown as
   Monday–Sunday dates.
2. **Ventas de la semana:** the big number. Below it, "Faltan $X para la meta"
   or, once crossed, "Meta cruzada".
3. **Propinas de la semana:** a marker (pill) with the week's tips, kept apart
   from sales.
4. **The race track:** a runner (horse or race car, owner's choice) moves from
   the start to a checkered finish line as sales grow. The finish line is the
   goal. Past the line there is a "zona de bono" so the runner keeps moving a
   little as the bonus grows, then stops at the end of the track.
5. **Message:** encouragement before the line; a celebration after it.
6. **Bonus cards:** the team bonus so far and the amount per person.

A clickable mockup was shared with CJ alongside this spec.

## 3. How the numbers are worked out

- **Week:** Monday 00:00 to the next Monday, in business days, using the venue's
  closing-hour cutoff (`venue_svc.business_day_bounds`). A sale after midnight on
  Sunday night belongs to Sunday's business day, same as the daily email.
- **Sales:** the sum of `total_cents` of tickets with status `CLOSED` in the week.
  This is the same figure as "Ingresos Netos (total cobrado)" in the daily email,
  so it already excludes tips. Voided and open tickets do not count.
- **Tips:** the sum of `tip_cents` of the same tickets. Shown only; not part of
  the bonus.
- **Bonus:** `max(0, sales − goal) × rate`, in integer cents (rate stored in
  basis points, rounded down to the cent). **Per person:** bonus ÷ number of
  staff, rounded down to the cent.
- The screen refreshes on every ticket close (existing socket event) and every
  60 seconds as a fallback.

## 4. Settings (owner only)

New keys in the `settings` table, edited by ADMIN in Ajustes. No values are
written in code: until the owner sets a goal, the screen says the goal is not
set up yet.

| Key | Meaning |
|---|---|
| `team_bonus.goal_cents` | Weekly sales goal (the finish line) |
| `team_bonus.rate_bp` | Bonus rate in basis points |
| `team_bonus.staff_count` | How many people share the bonus |
| `team_bonus.start_date` | First Monday the bonus counts |
| `team_bonus.runner` | `horse` or `car` |
| `team_bonus.enabled` | Show or hide the screen and its Meta button for everyone (off by default; CJ asked for this switch on 2026-12-18) |

Before `start_date` the screen still works, with a banner "De práctica: el bono
empieza el lunes …", so the team can get used to it.

## 5. Where it lives and who sees it

- New route `/meta`, open to every logged-in role (WAITER, BAR_STAFF,
  KITCHEN_STAFF, MANAGER, ADMIN).
- A "Meta" button in the NavBar (desktop and the bottom tabs), shown only while
  `team_bonus.enabled` is on. While hidden, the endpoint returns only
  `{"enabled": false}` and the page says the owner can show it in Ajustes.
- Backend: `GET /api/v1/team-bonus/week` returns the week, sales, tips, goal,
  bonus and per-person amounts, runner and start date. JWT required, any role.
  The settings keys themselves stay writable by ADMIN only.
- UI text in both `es.ts` and `en.ts`.

## 6. Goals, non-goals, anti-goals

**Goals**
- One glanceable screen, readable from a few metres away on the bar tablet.
- Numbers that match the daily email for the same days.

**Non-goals**
- No per-person sales ranking (the bonus is a team bonus).
- No payout recording; paying the bonus stays outside the POS.
- No change to the daily email, the Telegram bot or ticket close.

**Anti-goals (failure even if it works)**
- Showing cash expected, costs, margins or anything else from manager reports.
- A heavy query that slows the floor map: one indexed aggregate per refresh.
- Sales on the screen that differ from the daily email for the same week.

## 7. Tests

- `tests/test_team_bonus.py`: week bounds across the midnight cutoff; closed vs
  open/voided tickets; tips excluded from sales; bonus zero below the goal and
  correct above it; per-person rounding; screen data when the goal is unset.
- Frontend: `npm run build`.

## 8. Questions for CJ

1. Is the race screen as in the mockup what you want, with horse or car chosen
   in Ajustes?
2. Should the bonus use the POS sales total as is (it already excludes tips)?
   The spec assumes yes.
3. Show it during the practice weeks before the start date, as above?
