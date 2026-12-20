"""Two database connections: one for the connector's own tables, one that can only read business data."""

import json
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg.types.numeric import FloatLoader
from psycopg_pool import ConnectionPool

from . import config

_pools: dict[str, ConnectionPool] = {}


def plain_numbers(c: Any) -> None:
    c.adapters.register_loader("numeric", FloatLoader)


def pool(which: str) -> ConnectionPool:
    if which not in _pools:
        url = config.DATABASE_URL if which == "app" else config.ERP_DATABASE_URL
        _pools[which] = ConnectionPool(url, min_size=1, max_size=8, timeout=8, open=True, configure=plain_numbers, check=ConnectionPool.check_connection,
                                       kwargs={"row_factory": dict_row, "connect_timeout": 5})
    return _pools[which]


def close() -> None:
    while _pools:
        _pools.popitem()[1].close()


def rows(sql: str, args: Any = (), which: str = "app") -> list[dict[str, Any]]:
    with pool(which).connection() as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else []


def row(sql: str, args: Any = (), which: str = "app") -> dict[str, Any] | None:
    found = rows(sql, args, which)
    return found[0] if found else None


def erp(sql: str, args: Any = ()) -> list[dict[str, Any]]:
    return rows(sql, args, "erp")


def js(value: Any) -> Jsonb:
    return Jsonb(value, dumps=lambda v: json.dumps(v, default=str))


def like(text: str) -> str:
    """Search text for ILIKE, with its special characters switched off."""
    for ch in "\\%_":
        text = text.replace(ch, "\\" + ch)
    return f"%{text}%"
