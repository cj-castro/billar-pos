"""License core (code format, Ed25519 verify/sign, stage computation). Pure: no DB, no Flask.

Run (inside the backend image, with `cryptography` installed):

    python -m tests.test_license_core
"""
import base64
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import license_core as lc  # noqa: E402

passed = failed = 0
VECTORS = json.loads((Path(__file__).parent / 'fixtures' / 'license_test_vectors.json').read_text())
PRIV, PUB = VECTORS['test_private_key_b64'], VECTORS['test_public_key_b64']


def check(label, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}" + (f"  -- {detail}" if detail else ''))
    else:
        failed += 1
        print(f"FAIL  {label}" + (f"  -- {detail}" if detail else ''))


def invalid(code, keys):
    try:
        lc.parse_and_verify(code, keys)
    except lc.LicenseError as e:
        return e.code == 'LICENSE_INVALID'
    return False


def payload(paid_until):
    return {
        'v': 1, 'license_id': 'lic-1', 'bar_id': 'bar-1', 'bar_name': 'Bar Test',
        'install_id': 'inst-1', 'plan': 'standard', 'issued_at': '2026-11-30T12:00:00Z',
        'paid_until': paid_until, 'grace_days': 14, 'readonly_days': 30,
    }


def stage(paid_until, d):
    return lc.compute_stage(payload=payload(paid_until), today=date.fromisoformat(d), first_unlicensed=None)


def unlicensed(d):
    return lc.compute_stage(payload=None, today=date.fromisoformat(d), first_unlicensed=date(2027, 1, 1))


# 1.1 round trip
p = payload('2027-01-31')
code = lc.sign(p, PRIV)
check('1.1 sign -> parse_and_verify round trip', lc.parse_and_verify(code, [PUB]) == p)
check('1.1 code has BPL1 prefix and 3 parts', code.startswith('BPL1.') and code.count('.') == 2)

# 1.2 tampering
prefix, body, sig = code.split('.')
raw = bytearray(base64.urlsafe_b64decode(sig + '=' * (-len(sig) % 4)))
raw[0] ^= 0x01
bad_sig = base64.urlsafe_b64encode(bytes(raw)).rstrip(b'=').decode()
check('1.2 flipped signature byte -> LICENSE_INVALID', invalid(f'{prefix}.{body}.{bad_sig}', [PUB]))
check('1.2 wrong prefix BPL2 -> LICENSE_INVALID', invalid('BPL2.' + code[5:], [PUB]))
check('1.2 v=2 -> LICENSE_INVALID', invalid(lc.sign({**p, 'v': 2}, PRIV), [PUB]))
missing = {k: v for k, v in p.items() if k != 'install_id'}
check('1.2 missing field -> LICENSE_INVALID', invalid(lc.sign(missing, PRIV), [PUB]))
check('1.2 garbage -> LICENSE_INVALID', invalid('hello', [PUB]) and invalid('', [PUB]) and invalid('BPL1.!!.@@', [PUB]))

# 1.3 no keys
check('1.3 empty public_keys -> LICENSE_INVALID', invalid(code, []))

# 1.4 whitespace
spaced = ''.join(code[i:i + 40] + (' ' if (i // 40) % 2 == 0 else '\n') for i in range(0, len(code), 40))
check('1.4 code with spaces/newlines verifies', lc.parse_and_verify(spaced, [PUB]) == p)

# 1.5 dated stages, paid_until 2027-01-31
for d, exp in [
    ('2027-01-17', ('ok', 1)), ('2027-01-18', ('warning', 14)), ('2027-01-31', ('warning', 1)),
    ('2027-02-01', ('grace', 14)), ('2027-02-14', ('grace', 1)), ('2027-02-15', ('read_only', 30)),
    ('2027-03-16', ('read_only', 1)), ('2027-03-17', ('locked', None)),
]:
    got = stage('2027-01-31', d)
    check(f'1.5 paid_until 2027-01-31 on {d}', got == exp, f'got {got}, want {exp}')

# 1.6 unlicensed
for d, exp in [
    ('2027-01-01', ('activation', 14)), ('2027-01-14', ('activation', 1)),
    ('2027-01-15', ('read_only', 30)), ('2027-02-14', ('locked', None)),
]:
    got = unlicensed(d)
    check(f'1.6 no license on {d}', got == exp, f'got {got}, want {exp}')

# 1.7 shared vectors
for name, vcode in VECTORS['codes'].items():
    try:
        out = lc.parse_and_verify(vcode, [VECTORS['test_public_key_b64']])
        check(f'1.7 vector {name} verifies', out['v'] == 1)
    except lc.LicenseError as e:
        check(f'1.7 vector {name} verifies', False, e.code)
check('1.7 vectors comment marks test key', 'TEST KEY' in VECTORS.get('comment', ''))

# 1.9 perpetual
for d in ('1990-01-01', '2100-01-01'):
    got = stage(None, d)
    check(f'1.9 paid_until null on {d}', got == ('ok', None), str(got))

# extra: payload grace/readonly days are honoured
q = {**payload('2027-01-31'), 'grace_days': 7, 'readonly_days': 10}
got = lc.compute_stage(payload=q, today=date(2027, 2, 8), first_unlicensed=None)
check('extra custom grace_days/readonly_days', got == ('read_only', 10), str(got))

# fix round 1: signed payloads that would crash compute_stage are rejected
for label, bad in [
    ('paid_until 9999-12-31', {'paid_until': '9999-12-31'}),
    ('paid_until 1999-12-31', {'paid_until': '1999-12-31'}),
    ('paid_until 20270131', {'paid_until': '20270131'}),
    ('paid_until 2027-W05-1', {'paid_until': '2027-W05-1'}),
    ('paid_until int', {'paid_until': 20270131}),
    ('grace_days null', {'grace_days': None}),
    ('grace_days "14"', {'grace_days': '14'}),
    ('grace_days 10**9', {'grace_days': 10**9}),
    ('grace_days -1', {'grace_days': -1}),
    ('grace_days true', {'grace_days': True}),
    ('grace_days 366', {'grace_days': 366}),
    ('readonly_days null', {'readonly_days': None}),
    ('readonly_days -5', {'readonly_days': -5}),
    ('readonly_days 1.5', {'readonly_days': 1.5}),
]:
    check(f'fix1 {label} -> LICENSE_INVALID', invalid(lc.sign({**payload('2027-01-31'), **bad}, PRIV), [PUB]))
edge = lc.sign({**payload('2999-12-31'), 'grace_days': 365, 'readonly_days': 0}, PRIV)
check('fix1 bounds 2999-12-31 / 365 / 0 accepted', lc.parse_and_verify(edge, [PUB])['grace_days'] == 365)

# fix round 2: invisible characters from phones
dated = VECTORS['codes']['dated']
junk = ['\u200b', '\ufeff', '\u200e', '\u200f', '\u00a0']
messy = ''.join(dated[i:i + 25] + junk[(i // 25) % 5] for i in range(0, len(dated), 25))
check('fix2 code with U+200B/FEFF/200E/200F/00A0 verifies',
      lc.parse_and_verify('\ufeff' + messy, [PUB]) == lc.parse_and_verify(dated, [PUB]))

# fix round 3: forgery
fp, fbody, fsig = code.split('.')
forged = json.loads(base64.urlsafe_b64decode(fbody + '=' * (-len(fbody) % 4)))
forged['paid_until'] = '2099-01-01'
newbody = base64.urlsafe_b64encode(json.dumps(forged, sort_keys=True, separators=(',', ':')).encode()).rstrip(b'=').decode()
check('forgery (a) edited payload, original signature -> LICENSE_INVALID', invalid(f'{fp}.{newbody}.{fsig}', [PUB]))
from cryptography.hazmat.primitives import serialization as _s  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
other = base64.b64encode(Ed25519PrivateKey.generate().private_bytes(
    _s.Encoding.Raw, _s.PrivateFormat.Raw, _s.NoEncryption())).decode()
check('forgery (b) signed by another key -> LICENSE_INVALID', invalid(lc.sign(p, other), [PUB]))

# key guards: the test key never ships; every shipped key is a real Ed25519 public key
from app.services import license_key  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: E402


def _valid_pub(k):
    try:
        raw = base64.b64decode(k, validate=True)
        Ed25519PublicKey.from_public_bytes(raw)
        return len(raw) == 32
    except Exception:
        return False


check('guard: TEST public key is not in PUBLIC_KEYS', PUB not in license_key.PUBLIC_KEYS)
check('guard: every PUBLIC_KEYS entry is a valid 32-byte Ed25519 public key',
      all(_valid_pub(k) for k in license_key.PUBLIC_KEYS), f'{len(license_key.PUBLIC_KEYS)} keys')
# A release with no key would read every stored code as "no license" and start
# a 14-day countdown on every bar.
check('guard: PUBLIC_KEYS is not empty', len(license_key.PUBLIC_KEYS) > 0)

# Release-check vector: a code the owner signed with the real tool for a dummy
# install. It proves the shipped key is the owner's key.
RELEASE_CHECK = json.loads((Path(__file__).parent / 'fixtures' / 'license_release_check.json').read_text())
try:
    rc_payload = lc.parse_and_verify(RELEASE_CHECK['code'], list(license_key.PUBLIC_KEYS))
except lc.LicenseError as exc:
    rc_payload = {'error': exc.code}
check('guard: release-check vector verifies against the shipped PUBLIC_KEYS',
      rc_payload.get('bar_id') == 'release-check'
      and rc_payload.get('install_id') == '00000000-0000-4000-8000-000000000000'
      and rc_payload.get('paid_until') == '2000-01-01', rc_payload)
check('guard: release-check vector does NOT verify against the test key only',
      invalid(RELEASE_CHECK['code'], [PUB]))


print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
