import base64
import json

import pytest

from app.knowledge import TOKEN_HEADER, MissingUserTokenError, knowledge_tool, structured_inputs

NOW = 1_000_000
USER_CLAIMS = {
    "aud": "https://search.azure.com",
    "scp": "user_impersonation",
    "exp": NOW + 3600,
}


def token(**changes):
    claims = {key: value for key, value in (USER_CLAIMS | changes).items() if value is not None}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


@pytest.mark.parametrize("audience", ["https://search.azure.com/", USER_CLAIMS["aud"]])
def test_current_user_token_is_forwarded(audience):
    value = token(aud=audience, idtyp="user")

    assert structured_inputs(value, now=NOW) == {"search_auth_token": value}


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "not-a-token",
        "a.b.c",
        token(aud="https://ai.azure.com"),
        token(scp=None, roles=["Search Index Data Reader"]),
        token(idtyp="app"),
        token(exp=NOW + 30),
        token(exp=None),
    ],
    ids=[
        "missing",
        "empty",
        "garbage",
        "undecodable",
        "other audience",
        "application token",
        "application identity",
        "about to expire",
        "no expiry",
    ],
)
def test_requests_without_a_usable_user_token_are_refused(value):
    with pytest.raises(MissingUserTokenError):
        structured_inputs(value, now=NOW)


def test_knowledge_tool_only_retrieves_and_forwards_the_token():
    tool = knowledge_tool("https://search.example/", "kb", "connection")

    assert tool["allowed_tools"] == ["knowledge_base_retrieve"]
    assert tool["server_url"].startswith("https://search.example/knowledgebases/kb/mcp?")
    assert tool["headers"] == {TOKEN_HEADER: "{{search_auth_token}}"}
