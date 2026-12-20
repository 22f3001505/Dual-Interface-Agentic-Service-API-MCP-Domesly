"""Common HTTP lifecycle, probes, authentication and public error responses."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from typing import TYPE_CHECKING, Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel

from app import __version__, auth, db
from app.schemas import Error

if TYPE_CHECKING:
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager


class Failure(BaseModel):
    error: Error


PROBE_TIMEOUT = 3.0


async def scheduler_ready() -> bool:
    return all(await asyncio.gather(db.ready("reader"), db.ready("writer")))


def router() -> APIRouter:
    # Middleware validates the token. Declare the same security scheme in OpenAPI.
    return APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(HTTPBearer(auto_error=False))],
        responses={
            status: {"model": Failure} for status in (401, 403, 404, 409, 413, 422, 429, 503)
        },
    )


def make_app(
    service: Literal["api", "mcp", "agent"],
    *,
    readiness: Callable[[], Awaitable[bool]] = scheduler_ready,
    transport: "StreamableHTTPSessionManager | None" = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            async with transport.run() if transport else nullcontext():
                yield
        finally:
            await db.dispose()

    app = FastAPI(
        title=f"Domesly {service.upper()}",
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
                healthy = await readiness()
        except (TimeoutError, OSError):
            healthy = False
        if not healthy:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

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
