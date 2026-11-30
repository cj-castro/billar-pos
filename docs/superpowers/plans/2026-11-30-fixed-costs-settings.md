# Fixed Costs in Configuración Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the monthly fixed-costs editor into Configuración, start new installs with no fixed costs, and remind the owner (Inicio + Rentabilidad) until at least one cost is entered.

**Architecture:** Backend: drop the Bola 8 seed from init-db STEP 25 and add a `costos_fijos_pendientes` flag to the owner's `GET /home` pendientes. Frontend: the existing `FixedCostsEditor` becomes `components/FixedCostsSettings.tsx` (i18n + `PesoInput`), rendered in `SettingsPage`; Analytics keeps only a banner/link; Inicio shows the pendiente.

**Tech Stack:** Flask + SQLAlchemy + PostgreSQL, React + TypeScript + Vite, react-i18next.

**Spec:** `docs/superpowers/specs/2026-11-30-fixed-costs-settings-design.md`

## Global Constraints

- Web + backend only. Never change `mobile/`.
- Bola 8's existing `fixed_costs` rows must not change; only the empty-table seed goes.
- "Entered" = at least one row with `COALESCE(is_active, TRUE)` and `monto_cents > 0`.
- Fixed-cost API paths (`/api/v1/analytics/fixed-costs`) and profit math stay unchanged; owner-only as today.
- Section is owner only (`role === 'ADMIN'`), placed after `<OwnerLimits />`, anchor `id="costos-fijos"`.
- Every new UI string in both `frontend/src/i18n/es.ts` and `en.ts`; Spanish primary.
- Money in integer cents; money input via `frontend/src/components/PesoInput.tsx`.
- Plain-script tests on a `*scratch*` DB, listed in `backend/tests/ci_suite.txt`; no pytest.

## Review Focus

1. A list holding only a $0 cost (e.g. "Servicio Agua $0") must still show the reminders → test 1.4.
2. A removed cost (`is_active = false`) must not count as entered → test 1.3.
3. A manager must never see the flag or the section (owner-only numbers) → test 1.5 and Task 2 step 2.
4. Re-running init-db on a DB whose costs were all removed must not re-seed → test 1.6.
5. Rentabilidad must still render with zero fixed costs (no divide-by-zero in "% del total" / break-even) → Task 2 step 5 check.

---

### Task 1: Backend — no seed, pendientes flag

**Files:**
- Modify: `backend/app/__init__.py` (STEP 25, ~lines 760-802: keep the table, delete the seed block and prints; fix the comment)
- Modify: `backend/app/api/home.py` (`_pendientes`, inside `if is_admin:`)
- Create: `backend/tests/test_fixed_costs_settings.py`; add `test_fixed_costs_settings` to `backend/tests/ci_suite.txt`

**Interfaces:**
- Produces: `GET /api/v1/home` → `pendientes.costos_fijos_pendientes: bool`, present only for ADMIN.

- [ ] **Step 1: Write the failing test** (style of `tests/test_comps_staff.py`: scratch guard, `check()`, exit code). ADMIN and MANAGER tokens via `create_access_token`.
  - `1.1` fresh install: `SELECT count(*) FROM fixed_costs` == 0.
  - `1.2` ADMIN `GET /api/v1/home` → `pendientes.costos_fijos_pendientes is True`; then `POST /api/v1/analytics/fixed-costs {concepto:'Renta', mensual_cents:500000}` → 201 and flag is False.
  - `1.3` `PUT /api/v1/analytics/fixed-costs/<id> {mensual_cents:500000, is_active:false}` → flag True again.
  - `1.4` `POST ... {concepto:'Agua', mensual_cents:0}` only → flag still True.
  - `1.5` MANAGER `GET /api/v1/home` → `'costos_fijos_pendientes' not in pendientes`.
  - `1.6` with only inactive/$0 rows present, call the init-db CLI again (`app.test_cli_runner().invoke(args=['init-db'])`) → row count unchanged (no re-seed).
- [ ] **Step 2: Run it** on a fresh scratch DB via `scripts/ci/run_backend_tests.sh` → `FAIL 1.1` (seed present).
- [ ] **Step 3: Implement** — delete the seed; in `_pendientes`, when `is_admin`: `out['costos_fijos_pendientes'] = not _one("SELECT EXISTS (SELECT 1 FROM fixed_costs WHERE COALESCE(is_active, TRUE) AND monto_cents > 0) AS e")['e']`.
- [ ] **Step 4: Run** the full suite on a fresh scratch DB → `All backend CI tests passed.`; drop the scratch DB.

### Task 2: Frontend — Configuración section, reminders, Analytics cleanup

**Files:**
- Create: `frontend/src/components/FixedCostsSettings.tsx` (from `FixedCostsEditor`, `AnalyticsPage.tsx` ~lines 328-438)
- Modify: `frontend/src/pages/manager/SettingsPage.tsx` (after `{isAdmin && <OwnerLimits />}`, ~line 62)
- Modify: `frontend/src/pages/manager/AnalyticsPage.tsx` (remove `FixedCostsEditor` and its use ~line 549; banner/link in `Rentabilidad`)
- Modify: `frontend/src/pages/manager/ManagerDashboard.tsx` (pendientes, next to the 💲 Costos card ~line 230)
- Modify: `frontend/src/i18n/es.ts`, `frontend/src/i18n/en.ts` (new `fixedCosts` section)

**Interfaces:**
- Consumes: Task 1 `pendientes.costos_fijos_pendientes`; existing `GET/POST/PUT /analytics/fixed-costs`; Rentabilidad's `d.costos_fijos.mensual_cents`.
- Produces: `export function FixedCostsSettings()`; i18n keys `fixedCosts.*` (es / en):
  `title` "Costos fijos mensuales" / "Monthly fixed costs"; `perMonth` "{{amount}}/mes" / "{{amount}}/month";
  `help` "Renta, nómina, luz, impuestos… Se usan para la utilidad neta y el punto de equilibrio. Un cambio aplica a todo el historial." / "Rent, payroll, power, taxes… Used for net profit and break-even. A change applies to all past months.";
  `concept` "Concepto"/"Item"; `category` "Categoría"/"Category"; `monthly` "Mensual"/"Monthly"; `share` "% del total"/"% of total";
  `newConcept` "Nuevo concepto (p. ej. Renta)"/"New item (e.g. Rent)"; `add` "Agregar"/"Add"; `remove` "Quitar"/"Remove";
  `confirmRemove` "¿Quitar \"{{name}}\" de los costos fijos?"/"Remove \"{{name}}\" from fixed costs?";
  `invalid` "Escribe el concepto y el monto mensual"/"Enter the item and the monthly amount"; `saveError` "No se pudo guardar"/"Could not save";
  `empty` "Aún no hay costos fijos."/"No fixed costs yet.";
  `pending` "Registra tus costos fijos"/"Enter your fixed costs";
  `pendingHelp` "Sin ellos, la utilidad neta y el punto de equilibrio no son reales." / "Without them, net profit and break-even are not real.";
  `banner` "Sin costos fijos: la utilidad neta y el punto de equilibrio no son reales. Regístralos en Configuración." / "No fixed costs: net profit and break-even are not real. Enter them in Settings.";
  `goToSettings` "Ir a Configuración →"/"Go to Settings →"; `editInSettings` "Editar costos fijos en Configuración →"/"Edit fixed costs in Settings →".

- [ ] **Step 1:** Create `FixedCostsSettings` — same behaviour as `FixedCostsEditor` (list, inline edit, add, remove, audit via the same calls, invalidate `['an-fixed']` and `['an-rent']`), all text via `t('fixedCosts.*')`, amounts via `PesoInput` (cents in state), wrapper `id="costos-fijos"`, `fixedCosts.empty` when the list is empty, `help` line replacing the old footnote.
- [ ] **Step 2:** `SettingsPage`: `{isAdmin && <FixedCostsSettings />}` after `<OwnerLimits />`. On mount, if `location.hash === '#costos-fijos'`, scroll the element into view.
- [ ] **Step 3:** `ManagerDashboard`: when `p.costos_fijos_pendientes`, a card (same styling as 💲 Costos, amber) with `pending`, `pendingHelp`, and a `Link` to `/manager/settings#costos-fijos` showing `goToSettings`.
- [ ] **Step 4:** `AnalyticsPage`: delete `FixedCostsEditor` and its render; in `Rentabilidad`, when `cf.mensual_cents === 0` show an amber banner (`banner` + link `goToSettings`), else a small link `editInSettings`; both link to `/manager/settings#costos-fijos`.
- [ ] **Step 5:** Read `Rentabilidad` for any division by `cf.mensual_cents` / break-even with 0 and confirm it renders (guard with the existing pattern if not).
- [ ] **Step 6:** `cd frontend && npm run build` → no TypeScript errors.

### Task 3: Check, review, ship

- [ ] **Step 1:** Live check on a throwaway stack (`docker compose -p billar-fccheck`, `FRONTEND_PORT=8091`, fresh DB, from the repo folder): via the API, owner `GET /home` shows the flag; add a cost; flag clears. Tear the stack down (`down -v`, remove its images).
- [ ] **Step 2:** One whole-branch review (most capable model) against the spec; fix findings; re-run suite + build.
- [ ] **Step 3:** Commit, PR (call out: init-db change), merge on CJ's word.
