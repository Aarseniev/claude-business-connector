"""Orders, stock, invoices and sales. This connection can only read."""

from datetime import date
from typing import Any

from .db import erp, like

GROUPS = {
    "month": "to_char(o.ordered_on, 'YYYY-MM')",
    "product": "p.name",
    "category": "p.category",
    "customer": "c.name",
    "state": "c.state",
}


def limited(found: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    """Each query counts all matches, so Claude knows when it sees only a part."""
    total = found[0].pop("matches") if found else 0
    for r in found[1:]:
        r.pop("matches")
    out: dict[str, Any] = {"matches": total, "shown": len(found), "rows": found}
    if total > limit:
        out["note"] = "Only a part is shown. Use narrower filters to see the rest."
    return out


def customers(text: str) -> list[dict[str, Any]]:
    return erp("select id, name, city, state, email, payment_days from erp.customers where id = upper(%s) or name ilike %s or email ilike %s order by name limit 6",
               (text.strip(), like(text.strip()), like(text.strip())))


def orders(customer_id: str | None, status: str | None, since: date | None, until: date | None, limit: int) -> dict[str, Any]:
    return limited(erp("""select o.number, c.name as customer, o.ordered_on, o.status, o.shipped_on, o.tracking,
          (select sum(quantity * price) from erp.order_lines l where l.order_number = o.number) as total, count(*) over () as matches
        from erp.orders o join erp.customers c on c.id = o.customer_id
        where (%(c)s::text is null or o.customer_id = %(c)s) and (%(s)s::text is null or o.status = %(s)s)
          and (%(f)s::date is null or o.ordered_on >= %(f)s) and (%(t)s::date is null or o.ordered_on <= %(t)s)
        order by o.ordered_on desc, o.number desc limit %(n)s""",
        {"c": customer_id, "s": status, "f": since, "t": until, "n": limit}), limit)


def order(number: str) -> dict[str, Any] | None:
    found = erp("""select o.number, c.id as customer_id, c.name as customer, o.ordered_on, o.status, o.shipped_on, o.tracking
        from erp.orders o join erp.customers c on c.id = o.customer_id where o.number = upper(%s)""", (number.strip(),))
    if not found:
        return None
    lines = erp("""select l.sku, p.name, l.quantity, l.price, l.quantity * l.price as total from erp.order_lines l
        join erp.products p on p.sku = l.sku where l.order_number = %s order by p.name""", (found[0]["number"],))
    invoice = erp("select number, issued_on, due_on, total, paid, total - paid as open from erp.invoices where order_number = %s", (found[0]["number"],))
    return {**found[0], "lines": lines, "total": round(sum(r["total"] for r in lines), 2), "invoice": invoice[0] if invoice else None}


def stock(text: str, low_only: bool, limit: int) -> dict[str, Any]:
    return limited(erp("""select sku, name, category, price, in_stock, reorder_at, in_stock <= reorder_at as is_low, arriving, arriving_on, count(*) over () as matches
        from erp.products where (name ilike %s or sku ilike %s or category ilike %s) and (not %s or in_stock <= reorder_at)
        order by (in_stock <= reorder_at) desc, name limit %s""", (like(text), like(text), like(text), low_only, limit)), limit)


def unpaid(customer_id: str | None, overdue_days: int | None, limit: int) -> dict[str, Any]:
    found = erp("""select i.number, c.name as customer, c.email, i.order_number, i.issued_on, i.due_on, i.total, i.paid, i.total - i.paid as open,
          greatest(current_date - i.due_on, 0) as days_overdue, count(*) over () as matches, sum(i.total - i.paid) over () as open_total
        from erp.invoices i join erp.customers c on c.id = i.customer_id
        where i.paid < i.total and (%(c)s::text is null or i.customer_id = %(c)s) and (%(d)s::int is null or current_date - i.due_on >= %(d)s)
        order by i.due_on, i.number limit %(n)s""", {"c": customer_id, "d": overdue_days, "n": limit})
    total = found[0]["open_total"] if found else 0
    for r in found:
        r.pop("open_total")
    return {"open_total_of_all_matches": total, **limited(found, limit)}


def sales(since: date, until: date, group_by: str, limit: int) -> dict[str, Any]:
    key = GROUPS[group_by]
    order_by = "1" if group_by == "month" else "revenue desc, 1"
    found = erp(f"""select {key} as {group_by}, sum(l.quantity * l.price) as revenue, count(distinct o.number) as orders, sum(l.quantity) as units,
          count(*) over () as matches, sum(sum(l.quantity * l.price)) over () as all_revenue
        from erp.orders o join erp.order_lines l on l.order_number = o.number join erp.products p on p.sku = l.sku join erp.customers c on c.id = o.customer_id
        where o.status <> 'cancelled' and o.ordered_on between %s and %s group by 1 order by {order_by} limit %s""", (since, until, limit))  # noqa: S608
    total = found[0]["all_revenue"] if found else 0
    for r in found:
        r.pop("all_revenue")
    return {"from": since, "to": until, "revenue_total": total, "currency": "USD", "cancelled_orders": "not counted", **limited(found, limit)}
