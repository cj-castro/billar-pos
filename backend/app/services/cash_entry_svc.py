"""Validation of a cash entry (cash put into the open drawer)."""

SOURCES = ('SAFE', 'OWNER', 'OTHER')
MAX_AMOUNT_CENTS = 100_000_000
MAX_NOTE_LEN = 500

_MESSAGES = {
    'amount_cents': 'El monto debe ser mayor que $0.',
    'source': 'Origen inválido.',
    'note': 'Escribe una nota: de dónde viene el efectivo.',
}


def validate(data):
    """Return (amount_cents, source, note, None) or (None, None, None, field)
    where field names the first invalid field."""
    amount = data.get('amount_cents')
    if type(amount) is not int or not 1 <= amount <= MAX_AMOUNT_CENTS:
        return None, None, None, 'amount_cents'
    source = data.get('source')
    if not isinstance(source, str) or source not in SOURCES:
        return None, None, None, 'source'
    note = data.get('note')
    note = note.strip() if isinstance(note, str) else ''
    if not 1 <= len(note) <= MAX_NOTE_LEN:
        return None, None, None, 'note'
    return amount, source, note, None


TOO_LARGE_MESSAGE = 'El monto es demasiado grande.'


def message(field, data=None):
    """The Spanish message for the invalid field. A whole-number amount above
    MAX_AMOUNT_CENTS gets its own message; 'mayor que $0' would be wrong there."""
    if field == 'amount_cents' and data is not None:
        amount = data.get('amount_cents')
        if type(amount) is int and amount > MAX_AMOUNT_CENTS:
            return TOO_LARGE_MESSAGE
    return _MESSAGES[field]
