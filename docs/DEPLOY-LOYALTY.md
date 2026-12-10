# Loyalty rewards from frequenteasy — owner runbook

This feature lets the POS accept a reward that a customer shows as a 6-digit PIN from frequenteasy. It is **off by default**. With it off, no ticket, total or report changes. One migration (`060`). Web and backend only. The mobile app is not changed.

## What the feature does

A customer shows a PIN. A manager types it on the ticket. The POS asks frequenteasy who the customer is and which reward it is. The POS applies the reward to the ticket. When the ticket closes, the POS tells frequenteasy the reward was used. If the reward is removed or the ticket is cancelled, the POS gives it back to the customer.

You decide what each reward gives in the POS. You link each frequenteasy reward once to one of three things:

- a product (one unit free, or a percentage or amount off)
- free pool minutes on a running table session
- a discount on the bill (percentage with an optional cap, or a fixed amount), never on pool time

## How it installs

You run `scripts/promote-to-bar.sh <sha>` after the merge. The updater on the bar PC installs the version at 03:00. Migration `060` runs by itself, after the backup and rehearsal. Nothing else is needed.

The bar `.env` and `docker-compose.bar.yml` need **no change**. The scheduler container already runs. It now also sends the queued calls to frequenteasy every 60 seconds and checks frequenteasy's reward list every hour. Both do nothing while the feature is off.

## Turn it on (owner account only)

1. Open **Configuración → Lealtad (frequenteasy)**. Only the owner (ADMIN) sees it.
2. Type **Dirección de frequenteasy**. It must start with `https://`. The only plain `http://` addresses accepted are `localhost` and `127.0.0.1`.
3. Type the **Llave** (API key) that frequenteasy gave the bar. The POS never shows the key again. It only shows "configurada ✓". The key is not in any API answer, log, audit row or export. The generic settings API refuses to read or change `loyalty.*`.
4. Press **Guardar**. Press **Probar conexión**. It says how many rewards it found.
5. Switch on **Aceptar recompensas de frequenteasy**. The POS refuses to switch it on before the address and the key are saved.

If frequenteasy rejects the key later, this page shows "frequenteasy rechaza la llave: revísala." Fix the key. The queued calls then drain by themselves.

## Link the rewards

In the same page, the **Recompensas** list comes from frequenteasy. Press **Ligar** on each reward and pick one of:

- **Producto**: choose the products, or one menu category. Then choose a percentage (1 to 100) or an amount in pesos. A product reward has no maximum: it never takes more than the one unit is worth.
- **Tiempo de billar**: minutes from 1 to 600.
- **Descuento a la cuenta**: a percentage (with an optional maximum, which must be more than $0) or an amount in pesos.

A reward that is not linked cannot be applied. Staff see "Liga esta recompensa en Configuración → Lealtad." Editing a link later never changes a reward already on a ticket, because the ticket keeps its own copy.

Two rules to know:

- **Stock rule.** The PIN flow refuses a product reward when the item is out of stock. This can also refuse a reward whose item is already on the ticket, when that item was the last unit in stock. The manager can fix the stock or choose another reward.
- **Menu categories.** You cannot delete a menu category while a reward link uses it. Remove the link first.

## Knowing when frequenteasy rewards change

Each line of the list says what the reward gives, and for a product reward which products or category ("1 producto gratis · Cervezas").

The scheduler checks frequenteasy's reward list when it starts and then every hour, and saves a copy. From that copy the POS shows a green strip under the top bar to managers and the owner when:

- a reward is new and has no link ("1 recompensa nueva sin ligar");
- a linked reward changed its name in frequenteasy ("1 cambió de nombre"). The owner checks that the link still fits, then presses **Está bien** (or saves the link again). The POS keeps the name from when the reward was linked, so this warning catches a reward whose meaning changed under the same ID;
- a linked reward no longer exists in frequenteasy. Remove its link with **Quitar**.

The owner's strip has **Revisar** (to Configuración → Lealtad) and cannot be hidden. A manager's strip says "Avisa al dueño", has **Ver**, and can be hidden for the session. The owner's daily email lists the same notices.

Managers see the reward list read-only in Configuración (no address, key or link buttons). Only the owner links, edits or removes links.

## The PIN flow (manager or owner)

Waiters cannot enter PINs. Managers and the owner can.

1. Open the ticket. Press **Recompensa**.
2. Type the 6-digit PIN. Press **Buscar**. The POS shows the customer and the reward.
3. Press **Aplicar**. The reward line appears on the ticket and the total drops.
   - For a product reward, the item must be on the ticket. If it is not, the screen says "Agrega el producto para aplicar la recompensa".
   - For a pool reward, the ticket must be on a pool table. The timer does not need to be running. The free minutes go to the session that is running, or to the next session that starts.
   - Pool minutes carry over. If the players stop and start the timer again, or the ticket moves to another pool table, the next session gets the minutes the earlier sessions did not use. Each minute counts only once.
4. To remove a reward before closing, press **Quitar** on its line. The customer can use it again. For a pool reward, the pool time charge goes back up, also for sessions that already stopped.
   - Right after **Quitar**, the POS needs about a minute to give the reward back in frequenteasy. If you apply the same PIN again in that minute, the POS says "Se está regresando la recompensa; intenta en un minuto."
5. When the ticket closes, the line shows "ya usada" and the POS tells frequenteasy.

Five wrong PINs by the same user in 10 minutes block that user for a while ("Demasiados PIN incorrectos"). The owner is not blocked by a manager's wrong PINs.

## When frequenteasy is down

A frequenteasy outage never stops a ticket from opening, closing, printing or being cancelled.

- At the PIN screen the manager sees "frequenteasy no responde". The screen then offers **Aplicar sin confirmar**. The manager picks the reward the customer says they have. The line is marked "sin confirmar".
- The POS keeps the call in a queue. The first try happens on the next run of the background job (it runs every minute). After each failure it waits longer: 2, 4, 8, 16, 32 and then 60 minutes between tries. It does not give up.
- When frequenteasy answers, the POS looks the PIN up, checks it is the same reward, applies it and, if the ticket has closed, consumes it.
- If the check fails (wrong PIN, a different reward, or the reward is already on another ticket), the case goes to the review list below. The discount already given stays on the bill.

## The review list

**Configuración → Lealtad → Recompensas por revisar** (owner only) shows cases that need a person:

- an unconfirmed reward that frequenteasy refused (wrong PIN, other reward, already used elsewhere)
- a reward that frequenteasy refused to consume
- a reward the POS gave back, where frequenteasy refused the release (for example because it was already consumed)

Each case shows the ticket, the PIN (hidden except the last digits), the manager, the amount and the reason. Fix the case in frequenteasy if needed. Then press **Marcar resuelta** and type a note. The note is required and goes to the audit log.

The page also shows how many calls are still waiting to be sent.

## Reports

The owner's daily email has a row **Recompensas de lealtad** after "Descuentos y Promociones". The report **Promociones** has an entry with the same name (type `LOYALTY`). The printed bill shows each reward discount on its own line, "Recompensa: <cliente> · <recompensa>".

The amount is the discount plus the pool time saved by rewards on that day's **closed** tickets. The business day follows the venue timezone and closing hour, like the rest of the reports.

- Rewards that were **consumed** count.
- Rewards under **review** on a closed ticket also count. Their discount stayed on the bill, so leaving them out would make the report disagree with the money taken.
- Rewards that were **released** (given back) never count.
- Open, cancelled and void tickets never count.

The amount is information only. The discount part is already inside "Descuentos". The pool part is already inside the lower pool time figure.

## Try it on this computer with the fake

No real frequenteasy is needed. The fake keeps everything in memory. It is **for trials only**. Never run it at the bar.

The fake runs inside the POS backend container, so the POS reaches it at `127.0.0.1`. The POS address rule stays as it is.

1. Start the POS with `docker compose up` as usual.
2. In a terminal, run `scripts/dev/fake-frequenteasy.sh`. The fake is not in the backend image, so the script first copies `backend/app/dev/` into the running container, then runs `docker compose exec -d backend python -m app.dev.fake_frequenteasy ...` and prints the address, the key and the demo PINs. To use another compose file or project, set `COMPOSE_FILE` and `COMPOSE_PROJECT`.
   - Address: `http://127.0.0.1:8099`
   - Key: `demo-key-frequenteasy`
   - `111111` Ana, 1 cerveza gratis
   - `222222` Luis, 30 minutos de billar gratis
   - `333333` Marta, 10% de descuento en la cuenta
   - `444444` Pedro, 1 cerveza gratis
3. In Configuración → Lealtad, enter that address and key. Press **Probar conexión**. Link the three demo rewards. Open a ticket and try the PINs.
4. To see the outage flow, stop the fake, try a PIN, start it again and wait about two minutes. A restart gives all PINs back as new.
5. To stop it, run `scripts/dev/fake-frequenteasy.sh stop`. Restarting the backend container also stops it.

## For Girish (mobile, not in this work)

The mobile app does not change. Reward discounts already show in ticket totals. To enter a PIN on a phone, the app would need a PIN field that calls `POST /api/v1/tickets/<id>/loyalty` with `{"pin": "123456"}`, as a manager or owner. It would also need `POST /api/v1/tickets/<id>/loyalty/lookup` to preview the reward, and the reward lines from `loyalty_redemptions` on the ticket. Error codes come back as `{"error", "message"}`; the app can show `message`.

## What to hand to frequenteasy

Send `docs/frequenteasy-api-contract.md` to the frequenteasy owner. It lists every route, the states, the error codes and what the POS does with each error. It includes `POST /canjes/{id}/consumir`, which the first proposal did not have.

## For the pull request (high-risk areas)

Call these out: migration `060` and its models, `Ticket.recalculate_totals`, free pool time, ticket close, cancel, force-close, clean-ghosts and void-timer, the settings API, `factory_template.sql`, the scheduler (two always-on jobs), the role change that lets managers read the reward list, and the shared top strip (license banner + frequenteasy ribbon).
