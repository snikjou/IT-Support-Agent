"""Security rules every workflow must follow."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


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


def masked_names():
    """The identifier variables that both bootstrap scripts also store as secrets."""
    ps1 = (ROOT / "scripts" / "bootstrap.ps1").read_text()
    sh = (ROOT / "scripts" / "bootstrap.sh").read_text()
    powershell = re.findall(r"'(\w+)'", re.search(r"\$maskedNames = @\((.*?)\)", ps1, re.DOTALL)[1])
    bash = re.search(r"^masked_names=\((.*?)\)", sh, re.DOTALL | re.MULTILINE)[1].split()
    assert powershell == bash
    return powershell


def test_deploy_checks_masking_before_using_identifiers():
    jobs = load(ROOT / ".github" / "workflows" / "deploy.yml")["jobs"]
    for job in jobs.values():
        steps = job["steps"]
        names = [step.get("name") for step in steps]
        guard = names.index("Check that identifiers are masked")

        # The runner prints env and inputs, so nothing up to the check may hold a variable.
        assert "vars." not in str([job["env"], steps[:guard]])
        for name in masked_names():
            assert job["env"][f"MASK_{name}"] == f"${{{{ secrets.{name} }}}}"
            assert f"vars.{name} == secrets.{name}" in steps[guard]["env"][name]
            assert name in steps[guard]["run"]
