"""Common HTTP lifecycle, probes, authentication and public error responses."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager, nullcontext
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from app import PROJECT_TITLE, __version__, auth, db
from app.schemas import Error, Schema

if TYPE_CHECKING:
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager


class Failure(BaseModel):
    error: Error


class EmptyQuery(Schema):
    """Reject unexpected fields on endpoints that have no query parameters."""


NoQuery = Annotated[EmptyQuery, Query()]


PROBE_TIMEOUT = 3.0


async def scheduler_ready() -> bool:
    return all(await asyncio.gather(db.ready("reader"), db.ready("writer")))


def router() -> APIRouter:
    # Middleware validates the token. Declare the same security scheme in OpenAPI.
    return APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(HTTPBearer(auto_error=False))],
        responses={
            status: {"model": Failure}
            for status in (401, 403, 404, 405, 409, 410, 413, 422, 429, 503)
        },
    )


def make_app(
    service: Literal["api", "mcp", "agent"],
    *,
    readiness: Callable[[], Awaitable[bool]] = scheduler_ready,
    transport: "StreamableHTTPSessionManager | None" = None,
    maintenance: Callable[[], Coroutine[object, object, None]] | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            async with (
                transport.run() if transport else nullcontext(),
                asyncio.TaskGroup() as group,
            ):
                worker = group.create_task(maintenance()) if maintenance else None
                try:
                    yield
                finally:
                    if worker:
                        worker.cancel()
        finally:
            await db.dispose()

    app = FastAPI(
        title=PROJECT_TITLE,
        summary={
            "api": "Scheduling REST API",
            "agent": "Conversational agent",
            "mcp": "MCP server",
        }[service],
        version=__version__,
        lifespan=lifespan,
        openapi_url=None if service == "mcp" else "/openapi.json",
    )
    auth.install(app, service)

    @app.get("/health/live", tags=["Health"])
    async def live() -> dict[str, str]:
        return {"status": "live"}

    @app.get("/health/ready", tags=["Health"])
    async def ready() -> JSONResponse:
        try:
            # Leave time to send a response before the Docker health client gives up.
            async with asyncio.timeout(PROBE_TIMEOUT):
                # Load the cached verifier before reporting that we can accept requests.
                await asyncio.to_thread(auth.verification_key)
                healthy = await readiness()
        except (TimeoutError, OSError, auth.VerificationUnavailable):
            healthy = False
        if not healthy:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        # Routing and body parsing can fail before a domain handler runs.
        # Preserve protocol headers such as Allow without relaying request details.
        code, message = {
            400: ("bad_request", "Invalid request."),
            404: ("not_found", "Route not found."),
            405: ("method_not_allowed", "Method not allowed."),
        }.get(exc.status_code, ("http_error", "Unable to process this request."))
        headers = dict(exc.headers or {})
        if exc.status_code == 405 and service != "mcp":
            # Starlette reports only the first route on a shared path. Use the
            # same cached methods that we advertise to REST clients.
            path = getattr(request.scope.get("route"), "path", None)
            methods = app.openapi()["paths"].get(path, {})
            if methods:
                headers["Allow"] = ", ".join(sorted(method.upper() for method in methods))
        return JSONResponse(
            {"error": {"code": code, "message": message}},
            status_code=exc.status_code,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Do not reflect invalid values or arbitrary keys back into logs or prompts.
        error = exc.errors()[0]
        location = list(error.get("loc") or ("request",))
        where = str(location[0])
        if len(location) > 1 and error.get("type") != "extra_forbidden":
            where += f" field {location[1]}"
        return JSONResponse(
            {"error": {"code": "validation", "message": f"Invalid {where}. Check the schema."}},
            status_code=422,
        )

    return app
