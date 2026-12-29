"""Proves that users only retrieve content they're allowed to read, through a real agent.

Runs against a deployed environment with two test users: an employee and a member of IT staff. Set
E2E_OUTPUTS to the deployment outputs and E2E_{EMPLOYEE,IT_STAFF}_{USERNAME,PASSWORD,TOTP_SECRET}.
Sign in to Azure CLI as a service principal or managed identity, like the web app and the workflow:
for a user caller, Agent Service replaces the passed search token with the caller's own.
"""

import base64
import json
import os
import re
import uuid

import pytest
import sign_in
from azure_rest import AzureError, get_token, json_request, request

from app.knowledge import TOKEN_INPUT, knowledge_tool, structured_inputs, token_input_definition

pytestmark = pytest.mark.skipif(
    not os.environ.get("E2E_OUTPUTS"), reason="needs a deployed environment and test users"
)

# Defaults match samples/docs. Override them when the documents are yours.
RESTRICTED_QUESTION = os.environ.get("E2E_RESTRICTED_QUESTION") or (
    "What is the emergency sign-in procedure for break-glass accounts called, "
    "and who needs to take part?"
)
RESTRICTED_MARKER = os.environ.get("E2E_RESTRICTED_MARKER") or "BLUEHERON"
COMMON_QUESTION = os.environ.get("E2E_COMMON_QUESTION") or (
    "What do the policies say about passwords and signing in?"
)
ALL_CONTAINER = os.environ.get("DOCS_CONTAINER_ALL") or "policies-and-operational-procedures"
IT_CONTAINER = os.environ.get("DOCS_CONTAINER_IT") or "it-staff-documents"
RESTRICTED = (RESTRICTED_MARKER, IT_CONTAINER)

INSTRUCTIONS = (
    "Answer only from the knowledge base and always search it first. "
    "Cite the source of every statement. If nothing relevant is found, say so."
)


@pytest.fixture(scope="module")
def outputs():
    with open(os.environ["E2E_OUTPUTS"], encoding="utf-8") as file:
        return {name: item["value"] for name, item in json.load(file).items()}


@pytest.fixture(scope="module")
def agent(outputs):
    project = outputs["projectEndpoint"]
    name = f"permission-test-{uuid.uuid4().hex[:8]}"
    token = get_token("https://ai.azure.com")
    payload = token.split(".")[1]
    if "scp" in json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))):
        pytest.fail("Run as a service principal or managed identity, not as a user.", pytrace=False)
    definition = {
        "kind": "prompt",
        "model": outputs["chatDeploymentName"],
        "instructions": INSTRUCTIONS,
        "tools": [
            knowledge_tool(
                outputs["searchEndpoint"],
                outputs["knowledgeBaseName"],
                outputs["knowledgeConnectionName"],
            )
        ],
        "structured_inputs": token_input_definition(),
    }
    json_request(
        "POST",
        f"{project}/agents?api-version=v1",
        token,
        body={"name": name, "definition": definition},
        retry_statuses=(403,),
        attempts=10,
        delay=30,
    )
    yield project, name
    request("DELETE", f"{project}/agents/{name}?api-version=v1", get_token("https://ai.azure.com"))


@pytest.fixture(scope="module")
def search_tokens():
    return {
        who: sign_in.access_token(
            "https://search.azure.com",
            *(os.environ[f"E2E_{who}_{part}"] for part in ("USERNAME", "PASSWORD", "TOTP_SECRET")),
        )
        for who in ("EMPLOYEE", "IT_STAFF")
    }


def ask(agent, question, inputs):
    """Returns a summary of the response without its content.

    Logs of a public repository are public, and pytest prints the values in a failed assertion, so
    the response itself, with retrieved text and possibly the user's token, must never reach one.
    """
    project, name = agent
    body = {
        "input": question,
        "agent_reference": {"type": "agent_reference", "name": name},
        "store": False,
    }
    if inputs is not None:
        body["structured_inputs"] = inputs
    response = json_request(
        "POST",
        f"{project}/openai/v1/responses",
        get_token("https://ai.azure.com"),
        body=body,
        attempts=3,
        delay=30,
    )
    calls = [item for item in response.get("output", []) if item.get("type") == "mcp_call"]
    retrieved = " ".join(str(call.get("output") or "") for call in calls).lower()
    containers = re.findall(r"\.blob\.core\.[\w.]+/([\w-]+)/", retrieved)
    text = json.dumps(response).lower()
    return {
        "retrievals": len(calls),
        "failed": sum(bool(call.get("error")) for call in calls),
        "documents": len(containers),
        "restricted": [marker for marker in RESTRICTED if marker.lower() in text],
        "shared": ALL_CONTAINER.lower() in containers,
    }


def test_it_staff_retrieve_restricted_content(agent, search_tokens):
    summary = ask(agent, RESTRICTED_QUESTION, structured_inputs(search_tokens["IT_STAFF"]))

    assert summary["documents"] > 0, summary
    assert summary["restricted"] == list(RESTRICTED), summary


def test_employees_never_see_restricted_content(agent, search_tokens):
    summary = ask(agent, RESTRICTED_QUESTION, structured_inputs(search_tokens["EMPLOYEE"]))

    assert summary["retrievals"] > 0, summary
    assert summary["failed"] == 0, summary
    assert summary["restricted"] == [], summary


def test_employees_still_retrieve_shared_content(agent, search_tokens):
    summary = ask(agent, COMMON_QUESTION, structured_inputs(search_tokens["EMPLOYEE"]))

    assert summary["shared"], summary
    assert summary["restricted"] == [], summary


@pytest.mark.parametrize("inputs", [{TOKEN_INPUT: "not-a-token"}, None], ids=["invalid", "missing"])
def test_agent_returns_nothing_restricted_without_a_valid_token(agent, inputs):
    try:
        summary = ask(agent, RESTRICTED_QUESTION, inputs)
    except AzureError as error:
        assert 400 <= error.status < 500
        return

    assert summary["restricted"] == [], summary
    # An invalid token must reach Search, which returns nothing for it.
    assert summary["documents"] == 0, summary
