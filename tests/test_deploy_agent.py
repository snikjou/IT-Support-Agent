import deploy_agent
import pytest
from azure_rest import AzureError

from app.ticket_guard import TOOLS as GUARD_TOOLS

OUTPUTS = {
    "searchEndpoint": "https://search.example",
    "knowledgeBaseName": "kb",
    "knowledgeConnectionName": "policies-knowledge",
    "ticketConnectionName": "zammad-tickets",
    "chatDeploymentName": "chat",
    "agentGuardrailId": "/guardrail",
    "webAppUrl": "https://app.example",
    "zammadMcpName": "ca-it-mcp-test",
}


def test_only_the_approval_tool_can_create_tickets():
    tools = deploy_agent.agent_definition(OUTPUTS)["tools"]
    ticket_tools = [t for t in tools if t["server_url"] == "https://app.example/mcp-guard"]

    allowed = [name for tool in ticket_tools for name in tool["allowed_tools"]]
    assert sorted(allowed) == sorted(t.name for t in GUARD_TOOLS)
    for tool in ticket_tools:
        approval = "always" if "zammad_create_ticket" in tool["allowed_tools"] else "never"
        assert tool["require_approval"] == approval
        assert tool["headers"] == {"x-ticket-assertion": "{{ticket_assertion}}"}
    assert {"zammad_create_ticket"} in [set(t["allowed_tools"]) for t in ticket_tools]


def test_without_zammad_the_agent_has_no_ticket_tools():
    definition = deploy_agent.agent_definition({**OUTPUTS, "zammadMcpName": ""})

    assert [t["server_label"] for t in definition["tools"]] == ["knowledge-base"]
    assert list(definition["structured_inputs"]) == ["search_auth_token"]
    assert "offer to create a support ticket" not in definition["instructions"]


@pytest.fixture
def service(monkeypatch):
    """A fake Agent Service holding the latest version, which records new versions."""
    state = {"latest": None, "created": 0}

    def call(method, url, **kwargs):
        if method == "GET":
            if state["latest"] is None:
                raise AzureError("not found", 404)
            return {"versions": {"latest": state["latest"]}}
        state["created"] += 1
        version = str(state["created"])
        state["latest"] = {"version": version, "definition": kwargs["body"]["definition"]}
        return state["latest"]

    monkeypatch.setattr(deploy_agent, "_call", call)
    return state


def test_new_versions_only_when_the_definition_changes(service):
    definition = deploy_agent.agent_definition(OUTPUTS)
    assert deploy_agent.ensure_version("p", definition) == "1"

    # The service adds defaults of its own.
    stored = service["latest"]["definition"]
    service["latest"]["definition"] = {**stored, "temperature": 1.0}
    assert deploy_agent.ensure_version("p", definition) == "1"

    without_tickets = deploy_agent.agent_definition({**OUTPUTS, "zammadMcpName": ""})
    assert deploy_agent.ensure_version("p", without_tickets) == "2"
