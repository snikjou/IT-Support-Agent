"""The signed-in user's identity, passed through Agent Service to the ticket guard.

The web backend signs a short-lived assertion after validating the user's Entra token. It says only
who the user is; creating a ticket also needs a one-time confirmation (see confirmations.py).
"""

import time

import jwt

ASSERTION_INPUT = "ticket_assertion"
ASSERTION_HEADER = "x-ticket-assertion"
ISSUER = "it-support-web"
AUDIENCE = "ticket-guard"
LIFETIME_SECONDS = 900


class IdentityError(PermissionError):
    pass


def normalize_user(user: object) -> str:
    """A UPN as Zammad's login or email: lower case, printable ASCII, no spaces."""
    value = user.strip().lower() if isinstance(user, str) else ""
    if not 0 < len(value) <= 254 or not all("!" <= c <= "~" for c in value):
        raise IdentityError("Not a valid user name.")
    return value


def _require_key(key: str) -> None:
    if len(key) < 32:
        raise ValueError("The ticket assertion key must be at least 32 characters.")


def issue_assertion(
    key: str, user: str, conversation_id: str = "", now: float | None = None
) -> str:
    _require_key(key)
    issued = int(time.time() if now is None else now)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": normalize_user(user),
        "cid": conversation_id,
        "iat": issued,
        "exp": issued + LIFETIME_SECONDS,
    }
    return jwt.encode(claims, key, algorithm="HS256")


def read_assertion(key: str, token: str | None) -> tuple[str, str]:
    """The signed-in user, and the conversation the assertion was issued for (for traces)."""
    _require_key(key)
    if not token:
        raise IdentityError("Tickets need a signed-in user.")
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["HS256"],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.InvalidTokenError as error:
        raise IdentityError("The sign-in proof for tickets is invalid or expired.") from error
    return normalize_user(claims["sub"]), str(claims.get("cid") or "")


def verify_assertion(key: str, token: str | None) -> str:
    return read_assertion(key, token)[0]
