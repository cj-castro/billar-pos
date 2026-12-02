"""License service: install id, stored license, stage with trusted date and drawer hold.

Builds on license_core (pure format/verify/stage). This module adds the database:

    license.install_id          uuid of this install, created on first use
    license.code                the current license code (cleaned text)
    license.first_unlicensed_at local date (YYYY-MM-DD) the backend first saw "no license"
    license.max_seen_at         latest trusted instant seen (UTC ISO-8601 'Z')
    license.seen_wall_at        the wall clock at the last check (UTC ISO-8601 'Z')
    license.jump_from           a clock jump ahead: max_seen_at before the jump
    license.jump_to             ...and the wall clock that made the jump

Rules (docs/superpowers/specs/2026-11-30-licensing-design.md, "Stages",
"Trusted date"):

* Trusted date. At each check, base = stored max_seen_at, moved on by the
  wall time since the last check (below), and max_seen_at = max(base, now,
  latest ticket/cash-session timestamp). If now is more than 24 h behind it,
  the stage is computed from max_seen_at and `clock_behind` is set. Within
  24 h, `now` is used as is. Except for a forgiven jump ahead (below), the
  clock rule only moves the date forward, so it can only make a stage stricter
  by reaching a date the license really has passed.
  Ticket/cash rows are folded in when no max_seen_at is stored (first start on
  an existing bar, or the row was deleted) or when they are at most 24 h ahead
  of it. A row further ahead can only have been written with a clock that ran
  ahead; counting it would undo the reset that a newer license makes (below)
  and keep a paying bar restricted. While the app runs, every check advances
  max_seen_at, so no real evidence is lost.
* Clock turned back. At every check where seen_wall_at < now < stored + 24 h,
  flagged or not, max_seen_at moves on by the wall time that passed since the
  last check (now - seen_wall_at). A backwards step between two checks gains
  nothing, and the trusted date keeps pace with real time: an unpaid bar does
  not stay in grace by turning the clock back, once or a little every day.
  Accepted cost: a clock that stays up to 24 h behind keeps that offset
  without a flag; repeated small steps back add up until they reach the flag.
  Two checks are not advanced this way. One where the previous check was
  flagged and now is back within 24 h: that step is the clock being fixed (a
  clock reset to 2000 and then fixed must not push the date decades ahead);
  the cost is that wall time between those two checks is not counted. And a
  check 24 h or more ahead of the stored value: it is a jump (next rule). A PC that was off for more than 24 h therefore counts
  as a jump too, and is forgiven like one if the clock later goes back.
* Clock set far ahead (anchor). A check that raises max_seen_at by more than
  24 h records the jump: jump_from = max_seen_at before it, jump_to = now. The
  anchor is live until max_seen_at >= jump_to + 48 h (the jumped clock ran two
  days). While it is live:
    - if the clock is flagged as behind but now >= jump_from - 24 h, the jump
      was the glitch: max_seen_at = max(now, jump_from + (stored - jump_to)),
      anchor deleted. The time the jumped clock ran still counts, so jumping
      ahead and back again in a loop cannot hold the trusted date still. A
      paying bar whose clock is fixed recovers by itself.
    - with a cash session open, the stage of jump_from's local date is kept
      when it is looser, until max_seen_at >= jump_to + 36 h (never mid-shift).
  A further jump while the anchor is live does not move it, so neither rule
  can be stretched by jumping again.
* Applying a newer valid license resets max_seen_at to max(now, issued_at)
  and deletes the anchor: only the owner's signature can loosen the clock rule
  beyond the anchor.
* Never mid-shift. If a cash session is OPEN and the stage is stricter than on
  the day before it began, the earlier stage is kept until 36 h after 00:00
  local of the day the stricter stage began.
* A stored code that does not parse, does not verify, or is for another
  install counts as NO license (`license_unreadable` is set): activation from
  license.first_unlicensed_at, then read_only, then locked. Every successful
  apply() deletes first_unlicensed_at, so a code that later becomes unreadable
  starts a fresh 14-day activation, never an immediate read_only.
* Pasting the exact code that is already stored is a no-op success: it does
  not reset max_seen_at again.
* status() never raises. On an unexpected error (database unreachable, a bug)
  it logs and returns the last good result of this process (flagged `error`),
  or a permissive 'activation' result with no day count when none is known.

The service never uses the caller's db.session: every read and write,
including the venue time zone and name, goes through its own short
transaction (db.engine). A check in the middle of a request therefore never
commits or rolls back the request's pending work.
"""
import logging
import threading
import time
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.extensions import db
from app.services import license_core as lc
from app.services import license_key, venue_svc

log = logging.getLogger(__name__)

LicenseError = lc.LicenseError

K_INSTALL = 'license.install_id'
K_CODE = 'license.code'
K_FIRST = 'license.first_unlicensed_at'
K_MAX_SEEN = 'license.max_seen_at'
K_SEEN_WALL = 'license.seen_wall_at'
K_JUMP_FROM = 'license.jump_from'
K_JUMP_TO = 'license.jump_to'

CLOCK_TOLERANCE = timedelta(hours=24)
DRAWER_HOLD = timedelta(hours=36)
ANCHOR_LIFE = timedelta(hours=48)
CACHE_SECONDS = 60
STRICTNESS = {'ok': 0, 'warning': 1, 'activation': 2, 'grace': 3, 'read_only': 4, 'locked': 5}
_LOCK_KEY = 0x4250_4C31                  # pg advisory lock id ("BPL1"): apply() and checks

_lock = threading.Lock()
_cache = None          # (time.monotonic() when computed, result dict)
_last_good = None      # last result computed without error


# ── small helpers ────────────────────────────────────────────────────────────

def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return _utc(dt).strftime('%Y-%m-%dT%H:%M:%SZ')


def _parse_ts(value) -> datetime:
    """UTC instant from an ISO-8601 string ('Z' or offset; naive = UTC). Raises ValueError."""
    s = str(value).strip()
    if s.endswith('Z') or s.endswith('z'):
        s = s[:-1] + '+00:00'
    return _utc(datetime.fromisoformat(s))


def _clean(code: str) -> str:
    """The code as license_core reads it: no whitespace, no invisible format chars."""
    return ''.join(ch for ch in (code or '')
                   if not ch.isspace() and unicodedata.category(ch) != 'Cf')


def _get(conn, key):
    return conn.execute(text('SELECT value FROM settings WHERE key = :k'), {'k': key}).scalar()


def _put(conn, key, value):
    conn.execute(text(
        'INSERT INTO settings (key, value) VALUES (:k, :v) '
        'ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value'), {'k': key, 'v': value})


def _put_if_absent(conn, key, value) -> str:
    conn.execute(text(
        'INSERT INTO settings (key, value) VALUES (:k, :v) ON CONFLICT (key) DO NOTHING'),
        {'k': key, 'v': value})
    return _get(conn, key)


def _delete(conn, *keys):
    conn.execute(text('DELETE FROM settings WHERE key = ANY(:k)'), {'k': list(keys)})


def _read_ts(conn, key):
    """A stored instant, or None when absent or unreadable (past year 9999 in UTC too)."""
    raw = _get(conn, key)
    if not raw:
        return None
    try:
        return _parse_ts(raw)
    except (ValueError, OverflowError):
        log.warning('license: unreadable %s=%r; ignored', key, raw)
        return None


def _ensure_install_id(conn) -> str:
    current = (_get(conn, K_INSTALL) or '').strip()
    if current:
        return current
    new = str(uuid.uuid4())
    if _get(conn, K_INSTALL) is None:
        return _put_if_absent(conn, K_INSTALL, new)
    _put(conn, K_INSTALL, new)                 # a blank row: never a valid id
    return new


def _latest_activity(conn):
    """Latest ticket / cash-session timestamp in the database (None if none)."""
    return conn.execute(text(
        'SELECT GREATEST('
        ' (SELECT max(opened_at) FROM tickets), (SELECT max(closed_at) FROM tickets),'
        ' (SELECT max(opened_at) FROM cash_sessions), (SELECT max(closed_at) FROM cash_sessions))'
    )).scalar()


def _drawer_open(conn) -> bool:
    return bool(conn.execute(text(
        "SELECT EXISTS (SELECT 1 FROM cash_sessions WHERE status = 'OPEN')")).scalar())


def _verified(code, install):
    """Payload of a stored code if it verifies and is for this install, else None.

    A code that does not verify raises LicenseError (the caller decides).
    """
    payload = lc.parse_and_verify(code, list(license_key.PUBLIC_KEYS))
    if payload.get('install_id') != install:
        log.warning('license: stored license is for install %s, this is %s; ignoring it',
                    payload.get('install_id'), install)
        return None
    return payload


def _venue(conn):
    """(time zone, venue name), read on our own connection (same defaults as venue_svc)."""
    defaults = venue_svc._env_defaults()
    rows = dict(conn.execute(text(
        "SELECT key, value FROM settings WHERE key IN ('venue.timezone', 'venue.name')")).fetchall())
    tz_name = rows.get('venue.timezone') or defaults['venue.timezone']
    if not venue_svc._valid_tz(tz_name):
        tz_name = 'America/Mexico_City'
    return ZoneInfo(tz_name), rows.get('venue.name') or defaults['venue.name']


# ── public API ───────────────────────────────────────────────────────────────

def install_id() -> str:
    """This install's id; created (uuid) on first call."""
    with db.engine.begin() as conn:
        return _ensure_install_id(conn)


def clear_cache() -> None:
    global _cache
    with _lock:
        _cache = None


def status(now: datetime | None = None) -> dict:
    """Current license status. Never raises.

    With no `now`, the result is cached 60 s. An explicit `now` (tests, tools)
    always computes and leaves the cache alone.
    """
    global _cache, _last_good
    use_cache = now is None
    if use_cache:
        with _lock:
            cached = _cache
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return dict(cached[1])
    try:
        result = _compute(_utc(now) if now is not None else datetime.now(timezone.utc))
        _last_good = dict(result)
    except Exception:                                        # noqa: BLE001
        log.exception('license: status could not be computed; using a permissive fallback')
        result = _fallback()
    if use_cache:
        with _lock:
            _cache = (time.monotonic(), dict(result))
    return dict(result)


def apply(code: str, now: datetime | None = None) -> dict:
    """Verify and store a license code; return the new status.

    Raises LicenseError: LICENSE_INVALID (format/signature/fields),
    LICENSE_OTHER_INSTALL (for another install), LICENSE_OLDER (a different
    code whose issued_at is not newer than the stored license's). The exact
    code already stored returns the status without changing anything.
    """
    when = _utc(now) if now is not None else datetime.now(timezone.utc)
    keys = list(license_key.PUBLIC_KEYS)
    payload = lc.parse_and_verify(code, keys)
    try:
        issued = _parse_ts(payload['issued_at'])
    except (TypeError, ValueError, OverflowError):
        raise LicenseError('LICENSE_INVALID', 'bad issued_at')

    with db.engine.begin() as conn:
        conn.execute(text('SELECT pg_advisory_xact_lock(:k)'), {'k': _LOCK_KEY})
        install = _ensure_install_id(conn)
        if payload['install_id'] != install:
            raise LicenseError('LICENSE_OTHER_INSTALL',
                               f"license is for install {payload['install_id']}, this is {install}")
        stored = _get(conn, K_CODE)
        cleaned = _clean(code)
        if stored and stored.strip() == cleaned:
            log.info('license: %s is already applied; nothing changed', payload['license_id'])
            same = True
        else:
            same = False
        if stored and not same:
            try:
                old = _verified(stored, install)
                old_issued = _parse_ts(old['issued_at']) if old else None
            except (LicenseError, TypeError, ValueError, OverflowError):
                log.warning('license: stored license is unreadable; the new one replaces it')
                old_issued = None
            if old_issued is not None and issued <= old_issued:
                raise LicenseError('LICENSE_OLDER',
                                   f"issued {payload['issued_at']}, stored one issued {old['issued_at']}")
        if not same:
            _put(conn, K_CODE, cleaned)
            _put(conn, K_MAX_SEEN, _iso(max(when, issued)))
            # A code that later becomes unreadable then starts a fresh activation.
            # The new reset replaces any clock-jump anchor.
            _delete(conn, K_FIRST, K_JUMP_FROM, K_JUMP_TO)
    if not same:
        log.info('license: applied %s (paid_until %s)', payload['license_id'], payload['paid_until'])
    clear_cache()
    return status(now)


# ── computation ──────────────────────────────────────────────────────────────

def _compute(now: datetime) -> dict:
    with db.engine.begin() as conn:
        # Same lock as apply(): a check that read the old max_seen_at must not
        # write it back over the reset a newer license just made.
        conn.execute(text('SELECT pg_advisory_xact_lock(:k)'), {'k': _LOCK_KEY})
        tz, venue_name = _venue(conn)
        install = _ensure_install_id(conn)
        code = _get(conn, K_CODE)
        payload, unreadable = None, False
        if code:
            try:
                payload = _verified(code, install)
            except LicenseError as exc:
                log.warning('license: stored license is unreadable (%s); treating as no license', exc)
            unreadable = payload is None

        # Trusted date.
        max_seen, anchor = _trusted(conn, now)
        clock_behind = now < max_seen - CLOCK_TOLERANCE
        trusted = max_seen if clock_behind else now
        today = trusted.astimezone(tz).date()

        # First day seen without a license (stored once).
        first = None
        if payload is None:
            raw_first = _get(conn, K_FIRST)
            first = _parse_local_date(raw_first, tz) if raw_first else None
            if first is None:
                if raw_first:
                    log.warning('license: unreadable %s=%r; restarting it today', K_FIRST, raw_first)
                    _put(conn, K_FIRST, today.isoformat())
                    first = today
                else:
                    first = date.fromisoformat(_put_if_absent(conn, K_FIRST, today.isoformat()))
            if first > today:
                # A first day in the future is impossible: it would stretch the
                # activation without end. Count from today instead.
                log.warning('license: %s=%s is after today (%s); restarting it today',
                            K_FIRST, first, today)
                _put(conn, K_FIRST, today.isoformat())
                first = today

        stage, days_left = lc.compute_stage(payload=payload, today=today, first_unlicensed=first)
        held = False
        if STRICTNESS[stage] > 0 and _drawer_open(conn):
            earlier = _held_stage(payload, first, today, trusted, tz)
            if anchor is not None and max_seen < anchor[1] + DRAWER_HOLD:
                # The clock jumped ahead during this shift: keep jump_from's stage.
                before_jump = lc.compute_stage(payload=payload, today=anchor[0].astimezone(tz).date(),
                                               first_unlicensed=first)[0]
                if earlier is None or STRICTNESS[before_jump] < STRICTNESS[earlier]:
                    earlier = before_jump
            if earlier is not None and STRICTNESS[earlier] < STRICTNESS[stage]:
                stage, days_left, held = earlier, 0, True

    return {
        'stage': stage,
        'days_left': days_left,
        'bar_name': payload['bar_name'] if payload else venue_name,
        'paid_until': payload['paid_until'] if payload else None,
        'license_id': payload['license_id'] if payload else None,
        'install_id': install,
        'clock_behind': clock_behind,
        'perpetual': bool(payload) and payload['paid_until'] is None,
        'drawer_hold': held,
        'license_unreadable': unreadable,
        'error': False,
    }


def _trusted(conn, now):
    """Update and return (max_seen_at, live anchor (jump_from, jump_to) or None).

    See the module docstring: "Trusted date", "Clock turned back", "Clock set
    far ahead". Writes max_seen_at, seen_wall_at and the anchor keys.
    """
    stored = _read_ts(conn, K_MAX_SEEN)       # unreadable: as if absent (re-seeded below)
    seen_wall = _read_ts(conn, K_SEEN_WALL)
    jump_from, jump_to = _read_ts(conn, K_JUMP_FROM), _read_ts(conn, K_JUMP_TO)
    anchor = (jump_from, jump_to) if jump_from is not None and jump_to is not None else None
    if anchor is None and (_get(conn, K_JUMP_FROM) is not None or _get(conn, K_JUMP_TO) is not None):
        _delete(conn, K_JUMP_FROM, K_JUMP_TO)  # half an anchor, or unreadable: drop it
    if anchor is not None and (stored is None or stored >= anchor[1] + ANCHOR_LIFE):
        _delete(conn, K_JUMP_FROM, K_JUMP_TO)  # the jumped clock ran two days: not a glitch
        anchor = None

    base = stored
    forgiven = False
    if (stored is not None and seen_wall is not None
            and seen_wall < now < stored + CLOCK_TOLERANCE
            and (seen_wall >= stored - CLOCK_TOLERANCE or now < stored - CLOCK_TOLERANCE)):
        # Every check, flagged or not, moves on by the wall time since the last
        # one, so steps back (small or large) never stop the trusted date.
        # Not advanced: a check 24 h or more ahead (that is the anchor rule), and
        # the check where a flagged clock comes back within 24 h: that forward
        # step is the clock being fixed, and counting it as time would push a
        # paying bar ahead by however far its clock was behind.
        base = stored + (now - seen_wall)
    if (stored is not None and now < stored - CLOCK_TOLERANCE
            and anchor is not None and now >= anchor[0] - CLOCK_TOLERANCE):
        # The clock is back near where it was before the jump: the jump was the
        # glitch. The time the jumped clock ran still counts.
        log.warning('license: clock is back from a jump ahead (%s -> %s); jump forgiven',
                    _iso(anchor[0]), _iso(anchor[1]))
        base, forgiven, anchor = max(now, anchor[0] + (stored - anchor[1])), True, None
        _delete(conn, K_JUMP_FROM, K_JUMP_TO)

    candidates = [now]
    if base is not None:
        candidates.append(base)
    latest = _latest_activity(conn)
    if latest is not None:
        latest = _utc(latest)
        if base is None or latest <= base + CLOCK_TOLERANCE:
            candidates.append(latest)
    max_seen = max(candidates)

    if base is not None and now > base + CLOCK_TOLERANCE and anchor is None:
        log.warning('license: clock jumped ahead (%s -> %s); recording it', _iso(base), _iso(now))
        _put(conn, K_JUMP_FROM, _iso(base))
        _put(conn, K_JUMP_TO, _iso(now))
        anchor = (base, now)
    if forgiven or stored is None or max_seen > stored:
        _put(conn, K_MAX_SEEN, _iso(max_seen))
    _put(conn, K_SEEN_WALL, _iso(now))
    return max_seen, anchor


def _held_stage(payload, first, today, trusted, tz):
    """Stage to keep while the drawer is open, or None.

    Looks at the stage boundaries of the last days (a 36 h hold can only reach
    back to yesterday's boundary; one more day covers DST) and returns the
    stage before the earliest boundary whose hold has not run out.
    """
    def stage_on(d):
        return lc.compute_stage(payload=payload, today=d, first_unlicensed=first)[0]

    for back in (2, 1, 0):
        day = today - timedelta(days=back)
        before, after = stage_on(day - timedelta(days=1)), stage_on(day)
        if STRICTNESS[after] > STRICTNESS[before]:
            due_start = datetime.combine(day, dtime(0), tzinfo=tz)
            if trusted < due_start + DRAWER_HOLD:
                return before
    return None


def _parse_local_date(value, tz):
    """A stored date: 'YYYY-MM-DD', or a timestamp (read as its local date). None if unreadable."""
    s = str(value).strip()
    try:
        if 'T' in s or ' ' in s:
            return _parse_ts(s).astimezone(tz).date()
        return date.fromisoformat(s)
    except (ValueError, OverflowError):
        return None


def _fallback() -> dict:
    # Our own connection was rolled back by engine.begin(); the caller's
    # db.session is never used (it may hold the request's pending work).
    if _last_good is not None:
        result = dict(_last_good)
        result['error'] = True
        return result
    try:
        install = install_id()      # the owner needs it to ask for a fresh code
    except Exception:                                        # noqa: BLE001
        install = None
    return {
        'stage': 'activation', 'days_left': None, 'bar_name': None, 'paid_until': None,
        'license_id': None, 'install_id': install, 'clock_behind': False, 'perpetual': False,
        'drawer_hold': False, 'license_unreadable': False, 'error': True,
    }
