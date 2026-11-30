# Fixed costs in Configuración, empty on new installs, with reminders

Status: draft for CJ's approval (2026-11-30). Web + backend only; never `mobile/`.

## Why

Monthly fixed costs (rent, payroll, electricity, taxes...) drive net profit and
the break-even point. Every pool hall that uses the POS must enter its own, and
an owner looks for them in Configuración, not at the bottom of Analytics. A new
install must not show Bola 8's numbers.

## Today

- An owner-only editor sits at the bottom of Analytics → Rentabilidad
  (`FixedCostsEditor` in `frontend/src/pages/manager/AnalyticsPage.tsx`). It
  edits, adds and removes costs through `GET/POST/PUT /api/v1/analytics/fixed-costs`
  (owner only, audited). Its texts are Spanish only.
- init-db STEP 25 (`backend/app/__init__.py` ~line 780) fills an EMPTY
  `fixed_costs` table with Bola 8's 8 costs ($135,800/month). Every fresh install,
  and every machine built from `scripts/deploy/factory_template.sql` (which has no
  fixed costs), therefore starts with Bola 8's rent.
- A cost change applies to all past months (no dates). This stays as is.

## Goals

1. A "Costos fijos mensuales" section in Configuración (`/manager/settings`),
   owner only, below "Límites (solo dueño)". Same abilities as today: see the
   total per month, edit an amount, add a cost (concept, category, amount),
   remove one. Bilingual (es + en).
2. The editor leaves Analytics. Rentabilidad keeps a one-line link to it.
3. New installs start with no fixed costs: remove the Bola 8 seed from init-db.
   Bola 8's existing rows are untouched (the seed only ever ran on an empty table).
4. While no cost is entered, remind the owner:
   - Inicio (owner only), under pendientes: "Registra tus costos fijos", linking to
     Configuración.
   - Analytics → Rentabilidad: a banner "Sin costos fijos: la utilidad neta y el
     punto de equilibrio no son reales. Regístralos en Configuración." with a link.
   Both disappear as soon as one active cost with an amount above $0 exists.

## Non-goals

- Dates per cost ("valid from"); past months keep using the current amounts.
- A first-start setup screen (approach B, possible later on top of this).
- Changing the fixed-cost API paths or the profit calculations.

## Approaches

- **A. Reminders until entered (chosen by CJ).** Move the editor, start empty,
  remind on Inicio and in Rentabilidad.
- B. A first-start setup screen asking for name, logo and costs. Rejected for now:
  the POS has no setup flow, so it means building one; it can be added later.

## Design

- **Backend.**
  - init-db STEP 25: keep `CREATE TABLE IF NOT EXISTS fixed_costs`; delete the
    seeding block and its print lines.
  - `home.py` `_pendientes(is_admin)`: when `is_admin`, add
    `'costos_fijos_pendientes': True|False`. It is True when no row has
    `COALESCE(is_active, TRUE)` and `monto_cents > 0`.
  - No new endpoint. Rentabilidad's existing response already carries the
    fixed-cost total; the banner shows when that total is 0. (Claude's call:
    "entered" means at least one active cost above $0, so a list holding only
    "Servicio Agua $0" still counts as not entered.)
- **Frontend.**
  - Move `FixedCostsEditor` to its own component file
    (`frontend/src/components/FixedCostsSettings.tsx`), switch its texts to i18n
    keys in `es.ts` and `en.ts`, and money input to the existing `PesoInput`.
  - `SettingsPage.tsx`: render it for the owner after `<OwnerLimits />`, with an
    anchor `id="costos-fijos"` so links can jump to it.
  - `AnalyticsPage.tsx`: remove the editor; in Rentabilidad add the banner when the
    fixed-cost total is 0, else a small "Editar costos fijos en Configuración" link.
  - `ManagerDashboard.tsx` (Inicio): show the pendiente when
    `costos_fijos_pendientes` is true, linking to `/manager/settings#costos-fijos`.
- **Tests (plain-script, added to `ci_suite.txt`).**
  - Fresh install (CI scratch database): `fixed_costs` is empty after init-db.
  - `GET /home` as owner: `costos_fijos_pendientes` true when empty; false after
    `POST /analytics/fixed-costs` with an amount > 0; true again after that cost is
    removed; a $0 cost alone keeps it true. A manager's response has no such key.
  - Existing analytics/profitability tests keep passing with no seeded costs.

## For Bola 8

Nothing changes in the numbers. The costs move from Analytics to Configuración, and
no reminder appears because the costs already exist.
