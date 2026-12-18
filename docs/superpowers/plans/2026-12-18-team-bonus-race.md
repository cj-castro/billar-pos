# Plan: "Meta de la semana" team bonus race screen

Spec: `docs/superpowers/specs/2026-12-18-team-bonus-race-design.md`

1. **Service** `backend/app/services/team_bonus_svc.py`: `week_of`, `compute_bonus`
   (integer cents, rate in basis points, rounded down), `week_status` (closed
   tickets in the business week, tips apart, settings read through
   `settings_svc`). Test: `tests/test_team_bonus.py` section 1-2.
2. **Endpoint** `GET /api/v1/team-bonus/week` (`backend/app/api/team_bonus.py`,
   registered in `app/__init__.py`), any logged-in role. Test: section 4.
3. **Settings** in `backend/app/api/settings.py`: `team_bonus.goal_cents`,
   `rate_bp`, `staff_count` as bounded numbers; `runner` in horse/car;
   `start_date` as ISO date or blank. ADMIN only (existing rule). Test: section 3.
4. **Screen** `frontend/src/pages/TeamBonusPage.tsx` at `/meta` (all roles),
   NavBar link and bottom tab, refresh every 60 s and on `floor:update`
   (sent on every ticket close).
5. **Owner settings card** `frontend/src/components/TeamBonusSettings.tsx` in
   Ajustes (ADMIN only).
6. **Text** in `i18n/es.ts` and `en.ts` (`nav.meta`, `teamBonus.*`).
7. **Checks:** `scripts/ci/run_backend_tests.sh` on a fresh scratch DB;
   `npm ci && npm run build`. Add `test_team_bonus` to `ci_suite.txt`.
8. **Show/hide switch** (added on CJ's request): `team_bonus.enabled`, off by
   default, normalised to on/off, ADMIN only. Hidden = endpoint returns only
   `{"enabled": false}`, no NavBar button. Test: 2.0, 4.4, 4.5.
