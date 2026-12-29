"""The web backend: the web chat, health checks and the ticket guard that Agent Service calls.

Run with: uvicorn --factory app.main:app_from_environment
"""

import hmac
import logging
import os
import time
from collections.abc import Mapping
from contextlib import asynccontextmanager

from azure.data.tables import TableServiceClient
from azure.identity import DefaultAzureCredential
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp, StreamableHTTPSessionManager
from starlette.responses import Response
from starlette.routing import Route

from app import tracing
from app.confirmations import TableConfirmations
from app.ticket_guard import REQUIRED_UPSTREAM, TicketGuard, mcp_server
from app.web import ChatServices, SecurityHeaders, add_web_chat, chat_from_environment
from app.zammad_upstream import NO_USER, McpUpstream

GUARD_PATH = "/mcp-guard"
CONFIRMATIONS_TABLE = "confirmations"
HEALTH_CACHE_SECONDS = 30

log = logging.getLogger(__name__)


class RequireBearer:
    """Only callers with the ticket connection's token (the Foundry project) reach the guard."""

    def __init__(self, app, token: str):
        self.app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        given = dict(scope["headers"]).get(b"authorization", b"")
        if not hmac.compare_digest(given, self._expected):
            response = Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
            return await response(scope, receive, send)
        return await self.app(scope, receive, send)


def _secret(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "")
    if len(value) < 32:
        raise RuntimeError(f"{name} must be set to at least 32 characters.")
    return value


async def _upstream_problem(upstream) -> str | None:
    try:
        async with upstream.session(NO_USER) as session:
            tools = await session.tool_schemas()
    except Exception as error:
        log.warning("Zammad MCP server check failed: %s", type(error).__name__)
        return "the Zammad MCP server is unreachable"
    missing = sorted(
        name
        for name, parameters in REQUIRED_UPSTREAM.items()
        if name not in tools or not parameters <= set(tools[name].get("properties", {}))
    )
    return f"missing tools or parameters: {', '.join(missing)}" if missing else None


def create_app(
    env: Mapping[str, str],
    upstream=None,
    confirmations=None,
    chat: ChatServices | None = None,
) -> FastAPI:
    """`upstream`, `confirmations` and `chat` replace Zammad and Azure services in tests."""
    options = {"docs_url": None, "redoc_url": None, "openapi_url": None}
    upstream_url = env.get("TICKET_UPSTREAM_URL", "")
    key = ""
    if not upstream_url and upstream is None:
        app = FastAPI(**options)
    else:
        token = _secret(env, "MCP_HTTP_TOKEN")
        key = _secret(env, "TICKET_ASSERTION_KEY")
        upstream = upstream or McpUpstream(upstream_url, token)
        if confirmations is None:
            tables = TableServiceClient(
                endpoint=env["TABLE_ENDPOINT"], credential=DefaultAzureCredential()
            )
            confirmations = TableConfirmations(tables.get_table_client(CONFIRMATIONS_TABLE))
        manager = StreamableHTTPSessionManager(
            app=mcp_server(TicketGuard(upstream, confirmations), key),
            json_response=True,
            stateless=True,
        )

        @asynccontextmanager
        async def lifespan(app):
            async with manager.run():
                yield

        app = FastAPI(lifespan=lifespan, **options)
        app.router.routes.append(
            Route(GUARD_PATH, endpoint=RequireBearer(StreamableHTTPASGIApp(manager), token))
        )
        checked: list = [0.0, None]

        @app.get("/healthz/tickets")
        async def ticket_health() -> JSONResponse:
            if time.monotonic() - checked[0] >= HEALTH_CACHE_SECONDS or not checked[0]:
                checked[:] = [time.monotonic(), await _upstream_problem(upstream)]
            problem = checked[1]
            return JSONResponse({"status": problem or "ok"}, status_code=503 if problem else 200)

    @app.get("/healthz")
    async def health() -> dict:
        return {"status": "ok"}

    if chat:
        add_web_chat(app, chat, confirmations, key)
    app.add_middleware(SecurityHeaders)
    return app


def app_from_environment() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    for noisy in ("azure", "httpx2", "msal"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    tracing.configure(os.environ)
    return create_app(os.environ, chat=chat_from_environment(os.environ))
