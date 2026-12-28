"""Security rules every workflow must follow."""

import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = sorted((Path(__file__).resolve().parents[1] / ".github" / "workflows").glob("*.yml"))


def load(path):
    workflow = yaml.safe_load(path.read_text())
    # YAML 1.1 reads the "on" key as the boolean true.
    workflow["on"] = workflow.pop(True, workflow.get("on"))
    return workflow


def triggers(workflow):
    on = workflow["on"]
    return {on} if isinstance(on, str) else set(on)


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_actions_are_pinned_and_permissions_declared(path):
    workflow = load(path)

    assert "permissions" in workflow
    assert "pull_request_target" not in triggers(workflow)
    for job in workflow["jobs"].values():
        for step in [job, *job.get("steps", [])]:
            uses = step.get("uses", "./")
            assert uses.startswith("./") or re.search(r"@[0-9a-f]{40}$", uses), uses


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_pull_requests_never_get_azure_access_or_secrets(path):
    workflow = load(path)
    if "pull_request" not in triggers(workflow):
        return
    text = path.read_text()
    assert "id-token" not in text
    assert "azure/login" not in text
    assert "secrets." not in text
    assert not any("environment" in job for job in workflow["jobs"].values())
