"""Where an inventory item is used, and moving those uses to a replacement.

Retiring an item used to delete it from every recipe silently: the dishes kept
selling and stopped deducting it, so stock and food cost went wrong without
anyone noticing (Papas Francesa, Dec 2026). Now the 🗑️ delete refuses while
an active dish, modifier or portion pack still uses the item, and offers a
replacement: every recipe line, modifier rule and pack moves to that item,
then the old one is retired.

Sales deduct the recipe quantity in the item's own stock unit, so the
replacement must have the same stock unit (1 paquete stays 1 paquete).
"""
from app.extensions import db
from app.models.inventory import InsumoBase, InventoryItem, ModifierInventoryRule
from app.models.menu import MenuItem, Modifier
from app.services import portion_svc


def usage(item_id: str) -> dict:
    """Active uses of an item: dish recipes, modifier rules, portion packs."""
    recipes = (db.session.query(InsumoBase, MenuItem)
               .join(MenuItem, MenuItem.id == InsumoBase.menu_item_id)
               .filter(InsumoBase.inventory_item_id == item_id, MenuItem.is_active.is_(True))
               .order_by(MenuItem.name).all())
    modifiers = (db.session.query(ModifierInventoryRule, Modifier)
                 .join(Modifier, Modifier.id == ModifierInventoryRule.modifier_id)
                 .filter(ModifierInventoryRule.inventory_item_id == item_id, Modifier.is_active.is_(True))
                 .order_by(Modifier.name).all())
    packs = portion_svc.portions_of(item_id)
    return {
        'recipes': [{'menu_item_id': m.id, 'name': m.name, 'quantity': float(ib.quantity)} for ib, m in recipes],
        'modifiers': [{'modifier_id': m.id, 'name': m.name, 'quantity': float(r.quantity)} for r, m in modifiers],
        'packs': [{'id': p.id, 'name': p.name, 'portion_size': float(p.portion_size or 0)} for p in packs],
    }


def in_use(u: dict) -> bool:
    return bool(u['recipes'] or u['modifiers'] or u['packs'])


def candidates(item: InventoryItem) -> list[dict]:
    """Items that can replace `item`: active, same stock unit, not itself, not one of its packs."""
    rows = (InventoryItem.query
            .filter(InventoryItem.is_active.is_(True), InventoryItem.id != item.id,
                    InventoryItem.base_unit_key == item.base_unit_key)
            .order_by(InventoryItem.name).all())
    return [{'id': r.id, 'name': r.name, 'base_unit_key': r.base_unit_key,
             'stock_quantity': float(r.stock_quantity or 0)}
            for r in rows if r.portion_source_id != item.id]


def move_to(old: InventoryItem, new: InventoryItem) -> dict:
    """Move every recipe line, modifier rule and portion pack of `old` to `new`.
    Inactive dishes and modifiers move too (so reactivating them still works).
    Raises ValueError (code: message) and changes nothing on a problem; does
    not commit."""
    if new.id == old.id:
        raise ValueError('BAD_REPLACEMENT: elige otro producto, no el mismo')
    if not new.is_active:
        raise ValueError(f'BAD_REPLACEMENT: "{new.name}" está desactivado')
    if new.base_unit_key != old.base_unit_key:
        raise ValueError(f'BAD_REPLACEMENT: "{new.name}" se cuenta en {new.base_unit_key} y '
                         f'"{old.name}" en {old.base_unit_key}; el reemplazo debe usar la misma unidad')
    if new.portion_source_id == old.id:
        raise ValueError(f'BAD_REPLACEMENT: "{new.name}" es un paquete de "{old.name}"')

    lines = InsumoBase.query.filter_by(inventory_item_id=old.id).all()
    rules = ModifierInventoryRule.query.filter_by(inventory_item_id=old.id).all()
    packs = InventoryItem.query.filter_by(portion_source_id=old.id, is_active=True).all()

    # A dish (or modifier) that already uses the replacement would end up with
    # two lines for it: the owner decides that one by hand.
    dup_dishes = (db.session.query(MenuItem.name)
                  .join(InsumoBase, InsumoBase.menu_item_id == MenuItem.id)
                  .filter(InsumoBase.inventory_item_id == new.id,
                          InsumoBase.menu_item_id.in_([ln.menu_item_id for ln in lines] or ['']))
                  .order_by(MenuItem.name).all())
    dup_mods = (db.session.query(Modifier.name)
                .join(ModifierInventoryRule, ModifierInventoryRule.modifier_id == Modifier.id)
                .filter(ModifierInventoryRule.inventory_item_id == new.id,
                        ModifierInventoryRule.modifier_id.in_([r.modifier_id for r in rules] or ['']))
                .order_by(Modifier.name).all())
    if dup_dishes or dup_mods:
        names = ', '.join([d[0] for d in dup_dishes] + [m[0] for m in dup_mods])
        raise ValueError(f'REPLACEMENT_CONFLICT: {names} ya usa "{new.name}" además de "{old.name}". '
                         f'Quita "{old.name}" de esa receta a mano y vuelve a intentar.')

    for ln in lines:
        ln.inventory_item_id = new.id
        ln.deduction_unit_key = new.base_unit_key
    for r in rules:
        r.inventory_item_id = new.id
    for p in packs:
        portion_svc.link_portion(p, new, p.portion_size)
    db.session.flush()
    return {'recipes': len(lines), 'modifiers': len(rules), 'packs': [p.name for p in packs]}


def create_copy(old: InventoryItem, name: str) -> InventoryItem:
    """A new item named `name` with `old`'s unit, category, supplier, purchase
    settings, cost and portion link -- and no stock. For when the replacement
    does not exist yet. Bottles and boxes (with their shots / loose units) are
    created in Inventory -> + Nuevo instead. Does not commit."""
    from app.models.inventory import InventoryConversion
    name = (name or '').strip()
    if not name or len(name) > 100:
        raise ValueError('BAD_REPLACEMENT: escribe el nombre del producto nuevo (hasta 100 letras)')
    if InventoryItem.query.filter(db.func.lower(InventoryItem.name) == name.lower()).first():
        raise ValueError(f'DUPLICATE_NAME: ya existe un producto llamado "{name}"; usa otro nombre o elígelo en "Un producto que ya existe"')
    linked = InventoryConversion.query.filter(
        (InventoryConversion.from_item_id == old.id) | (InventoryConversion.to_item_id == old.id)).first()
    if old.item_type != 'STANDARD' or old.yields_item_id or linked:
        raise ValueError(f'BAD_REPLACEMENT: "{old.name}" es botella, caja o copeo; crea el nuevo en '
                         f'Inventario -> + Nuevo y luego elígelo aquí')
    new = InventoryItem(
        name=name, supplier=old.supplier, category=old.category, item_type='STANDARD',
        unit=old.unit, base_unit_key=old.base_unit_key, stock_quantity=0,
        low_stock_threshold=old.low_stock_threshold, unit_cost_cents=old.unit_cost_cents,
        purchase_unit_key=old.purchase_unit_key, purchase_pack_size=old.purchase_pack_size,
        purchase_cost_cents=old.purchase_cost_cents, stock_nature='SIMPLE', is_active=True)
    db.session.add(new)
    if old.portion_source_id:
        src = db.session.get(InventoryItem, old.portion_source_id)
        if src is not None and src.is_active:
            portion_svc.link_portion(new, src, old.portion_size)
    db.session.flush()
    return new
