"""Sign-in for the web chat: Entra ID authorization code flow with PKCE, tokens kept on the server.

Signing in gives the app a token for its own API, which it exchanges on behalf of the user for
Search and Storage tokens. Its only credential is the web app's managed identity, through a
federated credential.
"""

import asyncio
import hmac
import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import msal
from fastapi import APIRouter, HTTPException, Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse

from app.ticket_identity import IdentityError, normalize_user

SEARCH_SCOPE = "https://search.azure.com/user_impersonation"
STORAGE_SCOPE = "https://storage.azure.com/user_impersonation"
API_SCOPE_NAME = "access_as_user"  # this app's own scope, in infra/entra.bicep
RENEW_SECONDS = 300
CALLBACK_PATH = "/auth/callback"
# The __Host- prefix makes browsers require Secure and Path=/ and forbid a Domain.
SESSION_COOKIE = "__Host-session"
SIGNIN_COOKIE = "__Host-signin"
SESSION_SECONDS = 8 * 3600
SIGNIN_SECONDS = 600
MAX_ENTRIES = 1000

log = logging.getLogger(__name__)


class SignInError(Exception):
    """Sign-in failed. The message is safe to show the user."""


class UserTokens:
    """The signed-in user's on-behalf-of tokens. They never reach the browser."""

    def __init__(
        self,
        app: msal.ConfidentialClientApplication,
        api_scope: str,
        clock: Callable[[], float] = time.time,
    ):
        self._app, self._api_scope, self._clock = app, api_scope, clock
        self._exchanged: dict[str, tuple[float, str]] = {}

    async def get(self, scope: str) -> str | None:
        return await asyncio.to_thread(self._get, scope)

    def _get(self, scope: str) -> str | None:
        expires, token = self._exchanged.get(scope, (0, None))
        if expires - RENEW_SECONDS > self._clock():
            return token
        accounts = self._app.get_accounts()
        if not accounts:
            return None
        # The user's token for this app, renewed with the refresh token when it has expired.
        own = self._app.acquire_token_silent_with_error([self._api_scope], account=accounts[0])
        assertion = (own or {}).get("access_token")
        if not assertion:
            return None
        result = self._app.acquire_token_on_behalf_of(assertion, [scope])
        if "access_token" not in result:
            log.warning(
                "on-behalf-of exchange failed: %s %s",
                result.get("error"),
                result.get("error_codes"),
            )
            return None
        lifetime = int(result.get("expires_in", 0))
        self._exchanged[scope] = (self._clock() + lifetime, result["access_token"])
        return result["access_token"]


class EntraSignIn:
    def __init__(self, tenant_id: str, client_id: str, assertion: Callable[[], str]):
        self.tenant_id, self.client_id = tenant_id.lower(), client_id.lower()
        # An app asking for a token for itself has to name itself by client ID.
        self.api_scope = f"{self.client_id}/{API_SCOPE_NAME}"
        self._assertion = assertion
        self._http_cache: dict = {}

    def _app(self) -> msal.ConfidentialClientApplication:
        # One token cache per sign-in, so a user's tokens can't be read for anyone else.
        return msal.ConfidentialClientApplication(
            self.client_id,
            authority=f"https://login.microsoftonline.com/{self.tenant_id}",
            client_credential={"client_assertion": self._assertion},
            token_cache=msal.SerializableTokenCache(),
            http_cache=self._http_cache,
        )

    async def begin(self, redirect_uri: str) -> dict:
        """The code flow's state, with the address to send the browser to in `auth_uri`."""
        return await asyncio.to_thread(
            lambda: self._app().initiate_auth_code_flow([self.api_scope], redirect_uri=redirect_uri)
        )

    async def complete(self, flow: dict, params: dict) -> tuple[dict, UserTokens]:
        def redeem():
            app = self._app()
            return app, app.acquire_token_by_auth_code_flow(flow, params, [self.api_scope])

        try:
            app, result = await asyncio.to_thread(redeem)
        except (ValueError, RuntimeError) as error:  # state or nonce mismatch
            raise SignInError("Sign-in failed.") from error
        if "access_token" not in result:
            codes = result.get("error_codes") or []
            detail = f" (AADSTS{codes[0]})" if codes else ""
            raise SignInError(f"Sign-in failed{detail}.")
        return result.get("id_token_claims") or {}, UserTokens(app, self.api_scope)

    def identity(self, claims: dict, now: float | None = None) -> tuple[str, str, str]:
        """(object id, user principal name, display name) from a checked ID token.

        The token came straight from Entra ID over TLS, so the claims are checked but not the
        signature.
        """
        expected = {
            "aud": self.client_id,
            "tid": self.tenant_id,
            "iss": f"https://login.microsoftonline.com/{self.tenant_id}/v2.0",
        }
        if any(str(claims.get(name, "")).lower() != value for name, value in expected.items()):
            raise SignInError("Sign in with an account of this organization.")
        if not claims.get("oid") or claims.get("exp", 0) <= (time.time() if now is None else now):
            raise SignInError("Sign-in failed.")
        try:
            # The user principal name, not the email claim, which a user may be able to change.
            upn = normalize_user(claims.get("upn"))
        except IdentityError as error:
            raise SignInError(
                "This account has no user principal name this app accepts."
            ) from error
        return claims["oid"], upn, str(claims.get("name") or upn)


class Expiring:
    """Server-side entries under random keys. Old ones expire, and the oldest make room."""

    def __init__(self, seconds: float, clock: Callable[[], float] = time.time, size=MAX_ENTRIES):
        self._seconds, self._clock, self._size = seconds, clock, size
        self._entries: OrderedDict[str, tuple[float, object]] = OrderedDict()

    def add(self, value: object) -> str:
        now = self._clock()
        while self._entries and (
            len(self._entries) >= self._size or next(iter(self._entries.values()))[0] <= now
        ):
            self._entries.popitem(last=False)
        key = secrets.token_urlsafe(32)
        self._entries[key] = (now + self._seconds, value)
        return key

    def get(self, key: str):
        expires, value = self._entries.get(key, (0, None))
        return value if expires > self._clock() else None

    def pop(self, key: str):
        value = self.get(key)
        self._entries.pop(key, None)
        return value


@dataclass
class Session:
    user_id: str
    upn: str
    name: str
    tokens: object
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    conversations: dict = field(default_factory=dict)


class Sessions:
    """Sign-in sessions, kept in memory: the app runs as one replica."""

    def __init__(self, public_url: str):
        parts = urlsplit(public_url)
        self.origin = f"{parts.scheme}://{parts.netloc}".lower()
        self.entries = Expiring(SESSION_SECONDS)

    def require(self, request: Request) -> Session:
        session = self.entries.get(request.cookies.get(SESSION_COOKIE, ""))
        if session is None:
            raise HTTPException(401, "Sign in first.")
        return session

    def require_csrf(self, request: Request) -> Session:
        """For requests that change something: from our own pages, with the session's token."""
        session = self.require(request)
        origin = request.headers.get("origin", "").lower()
        token = request.headers.get("x-csrf-token", "")
        if origin != self.origin or not hmac.compare_digest(token.encode(), session.csrf.encode()):
            raise HTTPException(403, "Reload the page and try again.")
        return session


def _set_cookie(response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
    )


def auth_router(sign_in, sessions: Sessions, public_url: str) -> APIRouter:
    router = APIRouter()
    signins = Expiring(SIGNIN_SECONDS)
    redirect_uri = public_url.rstrip("/") + CALLBACK_PATH

    @router.get("/auth/login")
    async def login():
        flow = await sign_in.begin(redirect_uri)
        response = RedirectResponse(flow["auth_uri"], status_code=302)
        _set_cookie(response, SIGNIN_COOKIE, signins.add(flow), SIGNIN_SECONDS)
        return response

    @router.get(CALLBACK_PATH)
    async def callback(request: Request):
        flow = signins.pop(request.cookies.get(SIGNIN_COOKIE, ""))
        try:
            if flow is None:
                raise SignInError("The sign-in expired. Go back to the start page and try again.")
            claims, tokens = await sign_in.complete(flow, dict(request.query_params))
            user_id, upn, name = sign_in.identity(claims)
        except SignInError as error:
            return PlainTextResponse(str(error), status_code=400)
        sessions.entries.pop(request.cookies.get(SESSION_COOKIE, ""))
        key = sessions.entries.add(Session(user_id, upn, name, tokens))
        response = RedirectResponse("/", status_code=303)
        _set_cookie(response, SESSION_COOKIE, key, SESSION_SECONDS)
        response.delete_cookie(SIGNIN_COOKIE, path="/", secure=True, httponly=True)
        return response

    @router.post("/auth/logout")
    async def logout(request: Request):
        sessions.require_csrf(request)
        sessions.entries.pop(request.cookies.get(SESSION_COOKIE, ""))
        url = f"https://login.microsoftonline.com/{sign_in.tenant_id}/oauth2/v2.0/logout"
        response = JSONResponse({"url": url})
        response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True)
        return response

    return router
