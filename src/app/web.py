"""The web chat: sign-in, the chat API, source documents and the page itself."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx2
from azure.identity import ManagedIdentityCredential
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders

from app.agent_client import AgentClient, AgentError
from app.chat import Chat, agent_failure, chat_router
from app.sources import Documents, sources_router
from app.web_auth import EntraSignIn, Sessions, auth_router

STATIC = Path(__file__).parent / "static"
SETTINGS = (
    "AZURE_CLIENT_ID",
    "AZURE_TENANT_ID",
    "ENTRA_CLIENT_ID",
    "PUBLIC_URL",
    "FOUNDRY_PROJECT_ENDPOINT",
    "DOCS_BLOB_URL",
    "DOCS_CONTAINER_ALL",
    "DOCS_CONTAINER_IT",
)
# S105: a scope name, not a secret.
TOKEN_EXCHANGE_SCOPE = "api://AzureADTokenExchange/.default"  # noqa: S105
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "Strict-Transport-Security": "max-age=31536000",
}

log = logging.getLogger(__name__)


@dataclass
class ChatServices:
    """What the chat talks to. Tests replace these."""

    sign_in: object
    agent: object
    http: httpx2.AsyncClient
    documents: Documents
    public_url: str


def chat_from_environment(env: Mapping[str, str]) -> ChatServices | None:
    missing = [name for name in SETTINGS if not env.get(name)]
    if missing:
        log.warning("the web chat is off; not set: %s", ", ".join(missing))
        return None
    identity = ManagedIdentityCredential(client_id=env["AZURE_CLIENT_ID"])
    http = httpx2.AsyncClient()
    return ChatServices(
        sign_in=EntraSignIn(
            env["AZURE_TENANT_ID"],
            env["ENTRA_CLIENT_ID"],
            lambda: identity.get_token(TOKEN_EXCHANGE_SCOPE).token,
        ),
        agent=AgentClient(env["FOUNDRY_PROJECT_ENDPOINT"], identity, http),
        http=http,
        documents=Documents(
            env["DOCS_BLOB_URL"], [env["DOCS_CONTAINER_ALL"], env["DOCS_CONTAINER_IT"]]
        ),
        public_url=env["PUBLIC_URL"],
    )


class SecurityHeaders:
    """Adds the headers a response doesn't set itself. Pure ASGI, so streaming stays intact."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers if scope["type"] == "http" else send)


def add_web_chat(
    app: FastAPI, services: ChatServices, confirmations=None, assertion_key: str = ""
) -> None:
    sessions = Sessions(services.public_url)
    chat = Chat(services.agent, services.documents, confirmations, assertion_key)
    app.include_router(auth_router(services.sign_in, sessions, services.public_url))
    app.include_router(sources_router(services.documents, services.http, sessions))
    app.include_router(chat_router(chat, sessions))
    app.add_exception_handler(AgentError, agent_failure)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def page() -> FileResponse:
        return FileResponse(STATIC / "index.html")
