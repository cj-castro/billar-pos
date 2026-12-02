"""Pure license core: code format, Ed25519 sign/verify, stage computation.

Imports only the standard library and `cryptography` (no Flask, no app.*), because the
owner's tool loads this file by path.

Code format: "BPL1." + b64url(payload JSON, no padding) + "." + b64url(64-byte signature, no padding).
The signature covers the exact payload bytes.
"""
import base64
import binascii
import json
import re
import unicodedata
from datetime import date, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

PREFIX = 'BPL1.'
WARNING_DAYS = 14
GRACE_DAYS = 14
READONLY_DAYS = 30
ACTIVATION_DAYS = 14

REQUIRED_FIELDS = (
    'v', 'license_id', 'bar_id', 'bar_name', 'install_id', 'plan',
    'issued_at', 'paid_until', 'grace_days', 'readonly_days',
)


class LicenseError(Exception):
    def __init__(self, code, message=''):
        super().__init__(message or code)
        self.code = code


def _invalid(why):
    return LicenseError('LICENSE_INVALID', why)


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _b64d(text: str) -> bytes:
    if not re.fullmatch(r'[A-Za-z0-9_-]*', text):
        raise ValueError('bad base64url characters')
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def sign(payload: dict, private_key_b64: str) -> str:
    """Build a license code from a payload using a base64 raw 32-byte Ed25519 private key."""
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_key_b64))
    body = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return f'{PREFIX}{_b64e(body)}.{_b64e(key.sign(body))}'


def parse_and_verify(code: str, public_keys: list) -> dict:
    """Return the payload if `code` is signed by one of `public_keys`; else raise LicenseError."""
    text = ''.join(
        ch for ch in (code or '')
        if not ch.isspace() and unicodedata.category(ch) != 'Cf'
    )
    if not text.startswith(PREFIX):
        raise _invalid('wrong prefix')
    parts = text[len(PREFIX):].split('.')
    if len(parts) != 2:
        raise _invalid('wrong number of parts')
    try:
        body = _b64d(parts[0])
        signature = _b64d(parts[1])
    except (ValueError, binascii.Error):
        raise _invalid('bad base64')
    if len(signature) != 64:
        raise _invalid('bad signature length')

    verified = False
    for pub in public_keys or []:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(pub)).verify(signature, body)
            verified = True
            break
        except (InvalidSignature, ValueError, binascii.Error):
            continue
    if not verified:
        raise _invalid('signature does not verify')

    try:
        payload = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        raise _invalid('bad JSON')
    if not isinstance(payload, dict):
        raise _invalid('payload is not an object')
    if payload.get('v') != 1 or isinstance(payload.get('v'), bool):
        raise _invalid('unsupported version')
    for field in REQUIRED_FIELDS:
        if field not in payload:
            raise _invalid(f'missing field {field}')
    paid_until = payload['paid_until']
    if paid_until is not None:
        if not isinstance(paid_until, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', paid_until):
            raise _invalid('bad paid_until')
        try:
            parsed = date.fromisoformat(paid_until)
        except ValueError:
            raise _invalid('bad paid_until')
        if not 2000 <= parsed.year <= 2999:
            raise _invalid('paid_until year out of range')
    for field in ('grace_days', 'readonly_days'):
        value = payload[field]
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 365:
            raise _invalid(f'bad {field}')
    return payload


def compute_stage(*, payload, today: date, first_unlicensed):
    """Return (stage, days_left); days_left = days until the next stricter stage (None if none)."""
    if payload is None:
        start = first_unlicensed or today
        read_only_start = start + timedelta(days=ACTIVATION_DAYS)
        locked_start = read_only_start + timedelta(days=READONLY_DAYS)
        if today < read_only_start:
            return 'activation', (read_only_start - today).days
        if today < locked_start:
            return 'read_only', (locked_start - today).days
        return 'locked', None

    if payload.get('paid_until') is None:
        return 'ok', None
    paid = date.fromisoformat(payload['paid_until'])
    grace = payload.get('grace_days', GRACE_DAYS)
    readonly = payload.get('readonly_days', READONLY_DAYS)
    warning_start = paid - timedelta(days=WARNING_DAYS - 1)
    grace_start = paid + timedelta(days=1)
    read_only_start = paid + timedelta(days=grace + 1)
    locked_start = read_only_start + timedelta(days=readonly)
    if today < warning_start:
        return 'ok', (warning_start - today).days
    if today < grace_start:
        return 'warning', (grace_start - today).days
    if today < read_only_start:
        return 'grace', (read_only_start - today).days
    if today < locked_start:
        return 'read_only', (locked_start - today).days
    return 'locked', None
