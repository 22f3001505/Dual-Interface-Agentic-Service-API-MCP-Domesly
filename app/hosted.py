"""Single ASGI entry point for the hosted service. Compose runs separate processes."""

import asyncio
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Mount
from starlette.types import Receive, Scope, Send

from app import PROJECT_TITLE, __version__, api, frontend, mcp_server
from app.agent import main as agent
from app.agent import memory
from app.agent.client import local_mcp
from app.integrations.demo import run_demo

_demo_lock = asyncio.Lock()
_HOST_KEYS = ("VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL")


def _trusted(host: str) -> bool:
    configured = {value.lower() for key in _HOST_KEYS if (value := os.getenv(key))}
    # Keep only explicitly configured aliases while the public name changes.
    configured.update(
        alias.strip().lower()
        for alias in os.getenv("DOMESLY_PUBLIC_HOST", "").split(",")
        if alias.strip()
    )
    if not os.getenv("VERCEL") and not configured:
        return bool(re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::\d{1,5})?", host))
    return host.removesuffix(":443") in configured


@asynccontextmanager
async def lifespan(_: Starlette) -> AsyncIterator[None]:
    # All adapters share the same engines. MCP owns their shutdown and the
    # single audit worker. Expired turns also reconcile on authenticated use
    # if a suspended function could not run the periodic maintenance pass.
    async with (
        mcp_server.app.router.lifespan_context(mcp_server.app),
        asyncio.TaskGroup() as group,
    ):
        worker = group.create_task(memory.maintain_memory())
        try:
            yield
        finally:
            worker.cancel()


async def dispatch(scope: Scope, receive: Receive, send: Send) -> None:
    if scope["type"] != "http":
        await send({"type": "websocket.close", "code": 1008})
        return
    headers = Headers(scope=scope)
    hosts = headers.getlist("host")
    if len(hosts) != 1 or not _trusted(hosts[0].lower()):
        await JSONResponse({"error": "Invalid host"}, status_code=400)(scope, receive, send)
        return

    # Normalize trailing slashes before switching to a trusted service Host.
    # Otherwise the inner router could redirect callers to an internal URL.
    path = scope["path"].rstrip("/") or "/"
    if path == "/app" or path.startswith("/app/"):
        page = await frontend.response(path, scope)
        await page(scope, receive, send)
        return

    if path == "/" and scope["method"] in {"HEAD", "GET"}:
        if frontend.bundle is not None and frontend.prefers_html(headers):
            await RedirectResponse("/app/", headers={"Vary": "Accept"})(scope, receive, send)
            return
        await JSONResponse(
            {
                "service": PROJECT_TITLE,
                "version": __version__,
                **({"app": "/app/"} if frontend.bundle is not None else {}),
                "api": "/api/v1",
                "api_docs": "/docs",
                "integration_demo": "/demo/integrations",
                "agent": "/agent/api/v1",
                "agent_docs": "/agent/docs",
                "mcp": "/mcp",
                "readiness": ["/health/ready", "/agent/health/ready", "/mcp/health/ready"],
            },
            headers={"Vary": "Accept"},
        )(scope, receive, send)
        return

    if path == "/demo/integrations" and scope["method"] in {"GET", "HEAD"}:
        # A fixed scenario only. No caller-supplied input, credentials or external calls.
        if _demo_lock.locked():
            await JSONResponse({"error": "Demo busy"}, 429, headers={"Retry-After": "1"})(
                scope, receive, send
            )
            return
        async with _demo_lock:
            result = await run_demo()
        await JSONResponse(
            result, 200 if result["verified"] else 503, headers={"Cache-Control": "no-store"}
        )(scope, receive, send)
        return

    target, internal, prefix = api.app, b"api:8080", ""
    if path.startswith("/agent/"):
        target, internal, prefix = agent.app, b"agent:8080", "/agent"
    elif path in {"/mcp", "/mcp/health/live", "/mcp/health/ready"}:
        target, internal = mcp_server.app, b"mcp:8080"
        if path.startswith("/mcp/health/"):
            prefix = "/mcp"
        # The MCP SDK sees an internal Host, so check the browser's Origin
        # against the original authority before removing that public header.
        origins = headers.getlist("origin")
        if origins and origins != [f"https://{hosts[0]}"]:
            await JSONResponse({"error": "Invalid origin"}, status_code=403)(scope, receive, send)
            return

    scoped = dict(scope)
    scoped["path"] = path.removeprefix(prefix)
    scoped["root_path"] = prefix
    scoped["headers"] = [
        (name, value)
        for name, value in scope["headers"]
        if name.lower() not in {b"host", b"origin"}
    ] + [(b"host", internal)]
    token = local_mcp.set(mcp_server.app)
    try:
        await target(scoped, receive, send)
    finally:
        local_mcp.reset(token)


app = Starlette(lifespan=lifespan, routes=[Mount("/", app=dispatch)])
