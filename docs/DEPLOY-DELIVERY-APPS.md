# Delivery apps (Rappi and Uber Eats) — hand-off

One migration (`059`). Web and backend only. The mobile app is not changed.

## What changes for staff

- A new button, **🛵 Orden Uber Eats**, sits next to the Rappi button. The order number field works the same for both apps.
- Closing any app order now asks for **"Total del ticket de la app"**. The staff member cannot close the order without it.
- The screen asks for a confirmation if the app total is below the bill, or more than twice the bill.
- A manager can add or fix the app total later with **✏️ Editar Pago (PIN)**.
- Day and period sales still use menu prices. App totals show only in the owner table **Analytics → Caja → "Ventas por app"**.
- The mobile app still closes app orders without the total. Those orders show as **"Sin total"** in the owner table.
- Orders closed before this update have no app total either. They show under **"Sin total"** in the owner table. A manager can fill them in with **✏️ Editar Pago (PIN)** if wanted.

## How it installs

CJ runs `scripts/promote-to-bar.sh <sha>` after the merge. The updater on the bar PC installs the version at 03:00. It takes a backup and rehearses the migrations first. Migration `059` therefore runs by itself. It adds `tickets.delivery_app` and `tickets.app_total_cents`, and it marks every old delivery order as `RAPPI`.

## How to check (read-only)

Right after the update, only `RAPPI` should appear:

```
docker compose -f docker-compose.bar.yml exec postgres psql -U billiard -d billiardbar -c "SELECT delivery_app, count(*) FROM tickets WHERE ticket_type='DELIVERY' GROUP BY 1"
```

`UBER_EATS` rows appear only after staff open the first Uber Eats order.

Never pipe SQL or dumps through PowerShell. Use the `-c "..."` form shown above.

## For Girish (mobile, not in this work)

To match the web, the mobile app would need to send `delivery_app` when it opens a delivery order, ask for `app_total_cents` when it closes one, and show the app name on the order.

The mobile pay screen label "Pago externo (Rappi)" (`mobile/src/i18n/mobile.ts`, around lines 586 and 1532) also shows for Uber Eats orders. It should show the order's app instead.
