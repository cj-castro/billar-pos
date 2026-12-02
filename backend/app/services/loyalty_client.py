"""HTTP client for frequenteasy (loyalty rewards).

One call, one HTTP request: no retries here. The caller decides what to do when
frequenteasy is down. The API key is only sent in the Authorization header and
is never part of an exception message or of repr(Client).
"""
from urllib.parse import quote

import requests

TIMEOUT = 4.0  # seconds, connect + read


def _q(value) -> str:
    """One URL path segment: '/', '?', '#' and the rest are escaped."""
    return quote(str(value), safe='')


class FrequenteasyDown(Exception):
    """Network error, timeout, 5xx or invalid JSON."""


class FrequenteasyError(Exception):
    """A 4xx answer with the contract's JSON (or NO_CONFIGURADO, status 0)."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f'{status} {code}: {message}')
        self.status = status
        self.code = code
        self.message = message


class Client:
    def __init__(self, base_url: str, api_key: str, timeout: float = TIMEOUT):
        self.base_url = (base_url or '').rstrip('/')
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers['Authorization'] = f'Bearer {api_key}'

    def __repr__(self):
        return f'<frequenteasy.Client {self.base_url}>'

    def _call(self, method: str, path: str, body=None):
        try:
            resp = self._session.request(
                method, self.base_url + path, json=body, timeout=self.timeout)
        except requests.RequestException as e:
            raise FrequenteasyDown(f'frequenteasy no responde ({type(e).__name__})') from None
        if resp.status_code >= 500:
            raise FrequenteasyDown(f'frequenteasy respondió {resp.status_code}')
        try:
            data = resp.json()
        except ValueError:
            raise FrequenteasyDown('frequenteasy respondió algo que no es JSON') from None
        if resp.status_code >= 400:
            if not isinstance(data, dict):
                raise FrequenteasyDown('frequenteasy respondió un error inválido')
            raise FrequenteasyError(resp.status_code, str(data.get('error', 'ERROR')),
                                    str(data.get('message', '')))
        return data

    def rewards(self) -> list:
        return self._call('GET', '/recompensas')

    def lookup(self, pin: str) -> dict:
        return self._call('GET', f'/canjes/por-pin/{_q(pin)}')

    def apply(self, canje_id: str, ref: str) -> dict:
        return self._call('POST', f'/canjes/{_q(canje_id)}/aplicar', {'referenciaExterna': ref})

    def release(self, canje_id: str) -> dict:
        return self._call('POST', f'/canjes/{_q(canje_id)}/liberar')

    def consume(self, canje_id: str) -> dict:
        return self._call('POST', f'/canjes/{_q(canje_id)}/consumir')


def client_from_settings() -> Client:
    """Build a Client from loyalty.base_url / loyalty.api_key (needs an app context)."""
    from ..extensions import db
    from ..models.setting import Setting

    def val(key):
        row = db.session.get(Setting, key)
        return (row.value or '').strip() if row else ''

    base_url, api_key = val('loyalty.base_url'), val('loyalty.api_key')
    if not base_url or not api_key:
        raise FrequenteasyError(0, 'NO_CONFIGURADO', 'La lealtad no está configurada.')
    return Client(base_url, api_key)
