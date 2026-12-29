"""Restores an earlier web app image and agent version in one environment.

The registry keeps every image by digest and Agent Service keeps every agent version. Each
deployment's job summary lists both. Data, infrastructure and settings aren't restored.

Usage: python3 scripts/rollback.py --outputs outputs.json --resource-group NAME \
    --image-digest sha256:... --agent-version N
"""

import argparse
import json
import os
import re
import time

import deploy_agent
from azure_rest import AzureError, az

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
VERSION = re.compile(r"[1-9]\d{0,9}")
ATTEMPTS = 40
DELAY = 15

NOT_RESTORED = (
    "Not restored: documents, the search index and knowledge base, Zammad tickets, "
    "infrastructure, Entra app registrations, secrets and the Zammad MCP server. "
    "The next deployment replaces the web image and agent version again."
)


def app_state(group: str, name: str) -> dict:
    query = (
        "{image: properties.template.containers[0].image, latest: properties.latestRevisionName,"
        " ready: properties.latestReadyRevisionName}"
    )
    output = az(
        "containerapp", "show", "--resource-group", group, "--name", name,
        "--query", query, "--output", "json",
    )  # fmt: skip
    return json.loads(output)


def set_image(group: str, name: str, image: str, previous_revision: str) -> bool:
    """Whether a new revision with the image became ready."""
    az(
        "containerapp", "update", "--resource-group", group, "--name", name,
        "--image", image, "--output", "none",
    )  # fmt: skip
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(DELAY)
        state = app_state(group, name)
        if state["latest"] != previous_revision and state["ready"] == state["latest"]:
            return True
    return False


def serving_version(project: str) -> str:
    agent = deploy_agent._call("GET", f"{project}/agents/{deploy_agent.AGENT_NAME}?api-version=v1")
    selector = (agent.get("agent_endpoint") or {}).get("version_selector") or {}
    rules = selector.get("version_selection_rules") or [{}]
    return str(rules[0].get("agent_version") or "latest")


def check_version(project: str, version: str) -> None:
    url = f"{project}/agents/{deploy_agent.AGENT_NAME}/versions/{version}?api-version=v1"
    try:
        deploy_agent._call("GET", url)
    except AzureError as error:
        if error.status != 404:
            raise
        raise SystemExit(f"Agent version {version} doesn't exist in this environment.") from None


def roll_back(outputs: dict, group: str, digest: str, version: str) -> str:
    """Returns a summary of what changed."""
    if not DIGEST.fullmatch(digest):
        raise SystemExit("The image digest must look like sha256: followed by 64 hex characters.")
    if not VERSION.fullmatch(version):
        raise SystemExit("The agent version must be a number.")
    project, app = outputs["projectEndpoint"], outputs["webAppName"]
    check_version(project, version)
    state = app_state(group, app)
    repository, _, previous_digest = state["image"].partition("@")
    previous_version = serving_version(project)

    if digest != previous_digest:
        if not set_image(group, app, f"{repository}@{digest}", state["latest"]):
            failed = app_state(group, app)["latest"]
            set_image(group, app, state["image"], failed)
            raise SystemExit(
                "The web app didn't become ready with that image, so the previous one is back. "
                "The agent wasn't changed."
            )
    deploy_agent.pin_version(project, version)

    return (
        f"- Web image: `{previous_digest or 'unknown'}` -> `{digest}`\n"
        f"- Agent version: `{previous_version}` -> `{version}`\n\n{NOT_RESTORED}\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", required=True, help="outputs of infra/main.bicep, as JSON")
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--image-digest", required=True)
    parser.add_argument("--agent-version", required=True)
    args = parser.parse_args()
    with open(args.outputs, encoding="utf-8") as file:
        outputs = {name: item["value"] for name, item in json.load(file).items()}
    summary = roll_back(
        outputs, args.resource_group, args.image_digest.strip(), args.agent_version.strip()
    )
    print(summary)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as file:
            file.write(f"## Rolled back\n\n{summary}")


if __name__ == "__main__":
    main()
