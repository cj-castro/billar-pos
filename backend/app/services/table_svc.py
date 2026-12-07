"""Who holds a table, and freeing it safely.

"Cuenta solicitada" on a pool table stops the timer and frees the table for
the next group, but the unpaid ticket stays on that table until it is paid
(so the pending-payment card still says BT4, and sales by table stay right).
Until Dec 2026 that ticket still counted as "the open ticket" of the table:
the floor showed BT4 Disponible, yet opening a ticket on it or moving one
there crashed (uq_tickets_open_per_resource). Migration 065 makes that rule
ignore tickets whose bill was requested; this module keeps the other half
right: when the OLD ticket is later paid, cancelled or moved, it must not free
the table under the new group.
"""
from app.models.ticket import Ticket


def holder(resource_id: str, exclude_ticket_id: str | None = None) -> Ticket | None:
    """The OPEN ticket that occupies the table (bill not requested), if any."""
    q = Ticket.query.filter(Ticket.resource_id == resource_id, Ticket.status == 'OPEN',
                            Ticket.payment_requested.isnot(True))
    if exclude_ticket_id:
        q = q.filter(Ticket.id != exclude_ticket_id)
    return q.order_by(Ticket.opened_at.desc()).first()


def release(resource, leaving_ticket) -> bool:
    """`leaving_ticket` leaves `resource` (paid, cancelled, moved): free the
    table -- and retire a temporary one -- unless another group now holds it.
    Returns True when the table was freed."""
    if resource is None:
        return False
    if holder(resource.id, exclude_ticket_id=leaving_ticket.id) is not None:
        return False
    resource.status = 'AVAILABLE'
    if resource.is_temp:
        resource.is_active = False
    return True
