"""Knowledge retrieval on behalf of the signed-in user.

Azure AI Search returns unfiltered results when a query carries no user token, so every agent call
goes through `structured_inputs`, which refuses anything but a current user token for Search.

Call the agent with the web app's managed identity. For a user caller, Agent Service sets the
header from the caller's own identity and ignores the passed token.
"""

import base64
import json
import time

KNOWLEDGE_MCP_API = "2026-11-01-preview"
# S105: these are names of a template input and a header, not secrets.
TOKEN_INPUT = "search_auth_token"  # noqa: S105
TOKEN_HEADER = "x-ms-query-source-authorization"  # noqa: S105
# Azure AI Search, as the audience of v1 and v2 tokens.
SEARCH_AUDIENCES = {"https://search.azure.com", "880da380-985e-4198-81b9-e05b1cc53158"}


class MissingUserTokenError(PermissionError):
    pass


def knowledge_tool(search_endpoint: str, knowledge_base: str, connection_name: str) -> dict:
    return {
        "type": "mcp",
        "server_label": "knowledge-base",
        "server_url": f"{search_endpoint.rstrip('/')}/knowledgebases/{knowledge_base}/mcp"
        f"?api-version={KNOWLEDGE_MCP_API}",
        "require_approval": "never",
        "allowed_tools": ["knowledge_base_retrieve"],
        "project_connection_id": connection_name,
        "headers": {TOKEN_HEADER: "{{" + TOKEN_INPUT + "}}"},
    }


def token_input_definition() -> dict:
    return {
        TOKEN_INPUT: {
            "description": "The signed-in user's token for Azure AI Search.",
            "required": True,
            "schema": {"type": "string"},
        }
    }


def _claims(token: str) -> dict:
    # Only a sanity check: Search verifies the signature, and the token comes from Entra ID.
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}
    return claims if isinstance(claims, dict) else {}


def structured_inputs(user_search_token: str | None, now: float | None = None) -> dict:
    claims = _claims(user_search_token or "")
    delegated = "user_impersonation" in str(claims.get("scp", "")).split()
    expires = claims.get("exp")
    if (
        str(claims.get("aud", "")).rstrip("/") not in SEARCH_AUDIENCES
        or not delegated
        or claims.get("idtyp", "user") != "user"
        or not isinstance(expires, int | float)
        or expires <= (time.time() if now is None else now) + 60
    ):
        raise MissingUserTokenError("A current user token for Azure AI Search is required.")
    return {TOKEN_INPUT: user_search_token}
