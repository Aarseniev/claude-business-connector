"""Starts the server: python -m connector.app"""

import contextlib
import logging
from typing import Any
from urllib.parse import urlsplit

import anyio
import uvicorn
from anyio.to_thread import run_sync
from mcp.server.transport_security import TransportSecuritySettings

from . import config, db, demo, pages  # noqa: F401  (pages and demo add their addresses to the server)
from .server import server

log = logging.getLogger("connector")


def build() -> Any:
    hosts = [urlsplit(config.PUBLIC_URL).netloc, "127.0.0.1:*", "localhost:*"]
    origins = [config.PUBLIC_URL, "https://claude.ai", "https://claude.com"]
    app = server.streamable_http_app(stateless_http=True, json_response=True, max_request_body_size=200_000,
                                     transport_security=TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins))
    inner = app.router.lifespan_context

    async def tidy() -> None:
        while True:
            try:
                await run_sync(db.rows, "select app.clean_up()")
            except Exception as e:
                log.error("clean-up failed: %s", e)
            await anyio.sleep(3600)

    @contextlib.asynccontextmanager
    async def lifespan(a: Any) -> Any:
        async with inner(a), anyio.create_task_group() as tg:
            tg.start_soon(tidy)
            yield
            tg.cancel_scope.cancel()
        db.close()

    app.router.lifespan_context = lifespan
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for noisy in ("httpx", "httpx2", "anthropic", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # Only Caddy can reach this port, so its X-Forwarded-For can be trusted
    uvicorn.run(build(), host="0.0.0.0", port=config.PORT, proxy_headers=True, forwarded_allow_ips="*", access_log=False, server_header=False)
