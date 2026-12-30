"""Checks that Foundry Agent Service exports no traces of its own.

Its server-side traces record prompts, answers and tool data whatever the web app does, so the
Foundry project must not send them to Application Insights. This asks the deployed agent one
question, waits for traces to arrive and fails if anything other than the web app wrote one.

Usage: python3 scripts/check_traces.py --outputs outputs.json
"""

import argparse
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from azure_rest import get_token, json_request

from app.agent_client import AGENT_NAME
from app.knowledge import TOKEN_INPUT
from app.ticket_identity import ASSERTION_INPUT
from app.tracing import SERVICE_NAME

ARM = "https://management.azure.com"
LOGS = "https://api.loganalytics.io"
# Server spans arrive within seconds, and the message content within about three minutes.
WAIT_SECONDS = 180
POLL_SECONDS = 30
FIX = "See 'Foundry traces' in docs/tracing.md."


def insights_id(outputs: dict) -> str:
    group = outputs["projectId"].split("/providers/")[0]
    return f"{group}/providers/Microsoft.Insights/components/{outputs['appInsightsName']}"


def check_connections(outputs: dict) -> None:
    """A connection to another Application Insights would send traces where the query can't look."""
    url = f"{ARM}{outputs['projectId']}/connections?api-version=2026-11-01"
    expected = insights_id(outputs).lower()
    elsewhere = [
        connection
        for connection in json_request("GET", url, get_token(ARM))["value"]
        if connection["properties"]["category"] == "AppInsights"
        and connection["properties"]["target"].lower() != expected
    ]
    if elsewhere:
        raise SystemExit(f"The Foundry project sends traces to another Application Insights. {FIX}")


def workspace_id(outputs: dict) -> str:
    token = get_token(ARM)
    url = f"{ARM}{insights_id(outputs)}?api-version=2020-02-02"
    workspace = json_request("GET", url, token)["properties"]["WorkspaceResourceId"]
    url = f"{ARM}{workspace}?api-version=2025-07-01"
    return json_request("GET", url, token)["properties"]["customerId"]


def ask(outputs: dict) -> None:
    """Fake tokens: the answer doesn't matter, only that Agent Service ran the agent."""
    inputs = {TOKEN_INPUT: "not-a-token"}
    if outputs["zammadMcpName"]:
        inputs[ASSERTION_INPUT] = "not-an-assertion"
    base = f"{outputs['projectEndpoint']}/agents/{AGENT_NAME}/endpoint/protocols/openai"
    response = json_request(
        "POST",
        f"{base}/responses?api-version=v1",
        get_token("https://ai.azure.com"),
        body={
            "input": "What should I do if my VPN doesn't connect?",
            "store": False,
            "structured_inputs": inputs,
        },
        attempts=3,
        delay=30,
    )
    if response.get("status") != "completed":
        raise SystemExit("The agent didn't answer, so its traces can't be checked.")


def server_rows(workspace: str, since: datetime) -> int:
    query = (
        "union isfuzzy=true AppDependencies, AppRequests, AppTraces, AppEvents, AppExceptions, "
        "AppGenAIContent "
        f"| where TimeGenerated > datetime({since.isoformat()}) "
        f"| where column_ifexists('AppRoleName', '') != '{SERVICE_NAME}' "
        "| count"
    )
    result = json_request(
        "POST", f"{LOGS}/v1/workspaces/{workspace}/query", get_token(LOGS), body={"query": query}
    )
    return result["tables"][0]["rows"][0][0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", required=True, help="outputs of infra/main.bicep, as JSON")
    with open(parser.parse_args().outputs, encoding="utf-8") as file:
        outputs = {name: item["value"] for name, item in json.load(file).items()}
    check_connections(outputs)
    workspace = workspace_id(outputs)
    since = datetime.now(UTC) - timedelta(minutes=1)
    ask(outputs)
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        if server_rows(workspace, since):
            raise SystemExit(
                "Foundry Agent Service sent traces to Application Insights, and they include "
                f"prompts and answers. {FIX}"
            )
    print("Foundry Agent Service exported no traces.")


if __name__ == "__main__":
    main()
