"""Servir sin: serve a dish without optional ingredients that ran out.

The rule lives here so every client (web POS now, waiter app later) gets the
same answer from POST /tickets/<id>/items:

- offer():    after a failed stock check, which short ingredients staff may
              offer to leave out (only when EVERY shortage is one of them).
- validate(): before the stock check of a resend, whether the ingredients the
              customer agreed to leave out may really be left out right now.
- note():     the kitchen note, "sin cebolla, sin tomate · <waiter note>".

Only recipe lines (insumos_base) marked can_omit can be left out. An ingredient
a chosen modifier uses is never offered and never accepted: modifier stock is
always deducted, so leaving out "the recipe part" of it would be confusing for
the kitchen and is out of scope (spec: "Ingredients that come from modifiers").
"""
from decimal import Decimal

from app.extensions import db
from app.models.inventory import InsumoBase, InventoryItem, ModifierInventoryRule
from app.services import inventory_svc


def _recipe_rows(menu_item_id: str) -> dict[str, list]:
    """{inventory_item_id: [InsumoBase, ...]} for the dish."""
    rows: dict[str, list] = {}
    for ing in InsumoBase.query.filter_by(menu_item_id=menu_item_id).all():
        rows.setdefault(ing.inventory_item_id, []).append(ing)
    return rows


def _optional_ids(rows: dict[str, list]) -> set[str]:
    """Ingredients whose every recipe row for this dish is can_omit."""
    return {iid for iid, rs in rows.items() if rs and all(r.can_omit for r in rs)}


def _modifier_item_ids(modifiers_data: list) -> set[str]:
    """Inventory items used by the inventory rules of the chosen modifiers."""
    mod_ids = [m.get('modifier_id') for m in (modifiers_data or [])
               if isinstance(m, dict) and m.get('modifier_id')]
    if not mod_ids:
        return set()
    rules = ModifierInventoryRule.query.filter(ModifierInventoryRule.modifier_id.in_(mod_ids)).all()
    return {r.inventory_item_id for r in rules}


def offer(menu_item_id: str, modifiers_data: list, shortages: list[dict]) -> list[dict] | None:
    """What staff may offer to leave out, or None when the dish stays blocked.

    Returns [{inventory_item_id, name, available}] only when every shortage is
    a can_omit recipe line of this dish and none of those ingredients is used
    by a chosen modifier. One required (or modifier, or unknown) shortage
    means None: the dish is blocked exactly as before.
    `available` is the ingredient's current stock, so the client can say
    "Se acabó" (all 0) or "No alcanza" (some left, not enough for the line).
    """
    if not shortages:
        return None
    optional = _optional_ids(_recipe_rows(menu_item_id)) - _modifier_item_ids(modifiers_data)
    out = []
    for s in shortages:
        iid = s.get('inventory_item_id')
        if not iid or iid not in optional:
            return None
        out.append({'inventory_item_id': iid, 'name': s.get('name'),
                    'available': float(s.get('available') or 0)})
    return out


def validate(menu_item_id: str, modifiers_data: list, quantity: int,
             ids: list[str]) -> list[dict] | None:
    """The [{inventory_item_id, name}] to leave out, or None if the request is stale.

    Each id must be a can_omit recipe line of this dish, not used by a chosen
    modifier, and STILL short for this line (stock < recipe quantity x line
    quantity). Leaving out an ingredient that is in stock would skip a
    deduction for something actually served (spec anti-goal), so a restock
    between the question and the resend makes the whole request stale.

    Locks: every row this sale may touch (the full recipe including the ids
    to leave out, the modifier items, and their automatic parents) is locked
    here in ONE ascending-id pass, the same rule _ensure_available follows.
    Locking only the omitted rows first and the rest later in
    check_stock_for_item would give two concurrent sales opposite lock orders
    on a pair of rows (deadlock). The later check re-locks rows this
    transaction already holds, which does not wait.

    Auto-conversion is deliberately not attempted here: "short" compares the
    item's own stock only. An optional ingredient that is a shot or a loose
    cigarette (convertible from a bottle or pack) would only be offered when
    check_stock_for_item could not convert it, so this is a plain comparison.
    """
    wanted = list(dict.fromkeys(ids))  # unique, request order
    if not wanted:
        return None
    rows = _recipe_rows(menu_item_id)
    optional = _optional_ids(rows) - _modifier_item_ids(modifiers_data)
    if any(iid not in optional for iid in wanted):
        return None

    full = inventory_svc._needed_for(menu_item_id, modifiers_data, quantity)
    to_lock = set(full) | set(inventory_svc._automatic_parents(full.keys()).values()) | set(wanted)
    existing = {i for (i,) in db.session.query(InventoryItem.id)
                .filter(InventoryItem.id.in_(to_lock)).all()}
    locked = inventory_svc._lock_sorted(*existing)

    out = []
    for iid in wanted:
        item = locked.get(iid)
        if item is None:
            return None
        needed = sum((Decimal(str(r.quantity)) for r in rows[iid]), Decimal(0)) * quantity
        if Decimal(str(item.stock_quantity)) >= needed:
            return None  # no longer short: someone restocked
        out.append({'inventory_item_id': iid, 'name': item.name})
    return out


def note(names: list[str], user_note: str | None) -> str:
    """Kitchen note: "sin a, sin b" plus " · <waiter note>" when one was typed."""
    text = ', '.join(f'sin {n.lower()}' for n in names)
    extra = str(user_note).strip() if user_note is not None else ''
    if extra:
        return f'{text} · {extra}' if text else extra
    return text
