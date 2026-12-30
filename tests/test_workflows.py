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


WORKFLOW_DIR = ROOT / ".github" / "workflows"


@pytest.mark.parametrize("name", ["deploy.yml", "rollback.yml", "destroy.yml"])
def test_azure_workflows_check_masking_before_using_identifiers(name):
    jobs = load(WORKFLOW_DIR / name)["jobs"]
    azure_jobs = [job for job in jobs.values() if "id-token" in job.get("permissions", {})]
    assert azure_jobs
    for job in azure_jobs:
        steps = job["steps"]
        names = [step.get("name") for step in steps]
        guard = names.index("Check that identifiers are masked")

        # The runner prints env and inputs, so nothing up to the check may hold a variable.
        assert "vars." not in str([job["env"], steps[:guard]])
        for name in masked_names():
            assert job["env"][f"MASK_{name}"] == f"${{{{ secrets.{name} }}}}"
            assert f"vars.{name} == secrets.{name}" in steps[guard]["env"][name]
            assert name in steps[guard]["run"]


def token_resources():
    """Every resource that the deployment scripts and permission tests request a token for."""
    resources = set()
    for path in [*(ROOT / "scripts").glob("*.py"), *(ROOT / "tests" / "e2e").glob("*.py")]:
        text = path.read_text()
        constants = dict(re.findall(r'^(\w+) = "(https://[^"]+)"', text, re.MULTILINE))
        for argument in re.findall(r"(?<!def )\bget_token\(([^)]+)\)", text):
            resources.add(constants.get(argument, argument.strip('"')))
    return resources


@pytest.mark.parametrize("job", ["test", "production"])
def test_deploy_fetches_every_token_while_the_sign_in_is_fresh(job):
    steps = load(WORKFLOW_DIR / "deploy.yml")["jobs"][job]["steps"]
    login = next(i for i, s in enumerate(steps) if s.get("uses", "").startswith("azure/login@"))

    fetched = set(steps[login + 1]["run"].replace(";", " ").split())

    resources = token_resources()
    assert resources
    assert resources <= fetched


def test_production_waits_for_the_evaluation_and_the_reviewer():
    jobs = load(WORKFLOW_DIR / "deploy.yml")["jobs"]

    assert jobs["production"]["environment"] == "prod"
    assert set(jobs["production"]["needs"]) == {"test", "evaluate"}
    assert "if" not in jobs["production"]
