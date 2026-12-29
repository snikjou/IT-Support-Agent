"""Runs both bootstrap scripts against the fake CLIs in fake_cli.py."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUBSCRIPTION = "00000000-0000-0000-0000-000000000001"
STORAGE_ID = (
    "/subscriptions/00000000-0000-0000-0000-000000000009/resourceGroups/rg-docs"
    "/providers/Microsoft.Storage/storageAccounts/stdocsexample"
)
ALL_DOCS = "policies-and-operational-procedures"
# option name -> (bash flag, PowerShell parameter)
FLAGS = {
    "subscription": ("--subscription", "-SubscriptionId"),
    "location": ("--location", "-Location"),
    "repo": ("--repo", "-Repository"),
    "prefix": ("--prefix", "-Prefix"),
    "storage": ("--docs-storage-account-id", "-DocsStorageAccountId"),
    "zammad": ("--zammad-url", "-ZammadUrl"),
    "reviewer": ("--prod-reviewer", "-ProdReviewer"),
    "retention": ("--log-retention-days", "-LogRetentionDays"),
    "consent": ("--grant-admin-consent", "-GrantAdminConsent"),
    "grant_storage": ("--grant-existing-storage-access", "-GrantExistingStorageAccess"),
    "cleanup": ("--cleanup", "-Cleanup"),
    "plan": ("--plan", "-Plan"),
    "yes": ("--yes", "-Yes"),
}


def find_bash():
    if os.name != "nt":
        return shutil.which("bash")
    # A bare "bash" on Windows can resolve to WSL, so only accept a Git for Windows one.
    git = shutil.which("git")
    candidates = [Path(git).parents[1] / "bin" / "bash.exe"] if git else []
    candidates.append(Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Git/bin/bash.exe")
    return next((str(c) for c in candidates if c.exists()), None)


SHELLS = {
    name: path
    for name, path in (
        ("bash", find_bash()),
        ("pwsh", shutil.which("pwsh")),
        ("powershell", shutil.which("powershell")),
    )
    if path
}


def posix(path):
    text = Path(path).resolve().as_posix()
    if os.name == "nt":
        drive, rest = text.split(":", 1)
        text = f"/{drive.lower()}{rest}"
    return text


class Sandbox:
    def __init__(self, directory):
        self.repo = directory / "repo"
        for name in ("scripts", "infra"):
            shutil.copytree(ROOT / name, self.repo / name)
        self.shell_shims = directory / "bin-sh"
        self.cmd_shims = directory / "bin-cmd"
        self.shell_shims.mkdir()
        self.cmd_shims.mkdir()
        fake = Path(__file__).with_name("fake_cli.py")
        for tool in ("az", "gh", "git"):
            shim = self.shell_shims / tool
            shim.write_bytes(
                f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" '
                f'"{fake.as_posix()}" {tool} "$@"\n'.encode()
            )
            shim.chmod(0o755)
            (self.cmd_shims / f"{tool}.cmd").write_text(f'@"{sys.executable}" "{fake}" {tool} %*\n')
        self.state_file = directory / "state.json"
        self.save(
            {
                "repository": "Example-Org/it-support-agent",
                "subjectPrefix": "repo:Example-Org@1/it-support-agent@2",
                "current": "00000000-0000-0000-0000-000000000008",
                "groups": {},
                "apps": [],
                "adGroups": [],
                "roleAssignments": {},
                "providers": {"Microsoft.Storage": "Registered"},
                "servicePrincipals": [],
                "containers": [ALL_DOCS],
                "deployments": {},
                "environments": {},
                "variables": {},
                "secrets": {},
                "privateReporting": False,
                "dependencyGraph": False,
                "calls": [],
                "changes": [],
            }
        )

    def state(self):
        return json.loads(self.state_file.read_text())

    def save(self, state):
        self.state_file.write_text(json.dumps(state))

    def run(self, shell, **options):
        options = {"subscription": SUBSCRIPTION, "location": "eastus", "yes": True, **options}
        arguments = []
        for name, value in options.items():
            if value is None or value is False:
                continue
            arguments.append(FLAGS[name][0 if shell == "bash" else 1])
            if value is not True:
                arguments.append(value)
        environment = {**os.environ, "FAKE_STATE": str(self.state_file)}
        if shell == "bash":
            # Git's bash puts its own tools first on PATH, so prepend the shims inside bash.
            command = [SHELLS[shell], "-c", 'PATH="$1:$PATH"; shift; exec bash "$@"', "_"]
            command += [posix(self.shell_shims), "scripts/bootstrap.sh", *arguments]
        else:
            shims = self.cmd_shims if os.name == "nt" else self.shell_shims
            environment["PATH"] = f"{shims}{os.pathsep}{environment['PATH']}"
            command = [SHELLS[shell], "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
            command += ["-File", "scripts/bootstrap.ps1", *arguments]
        return subprocess.run(
            command,
            cwd=self.repo,
            env=environment,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )


def succeed(result):
    assert result.returncode == 0, result.stdout + result.stderr


def normalized(changes):
    # Each run generates its own MCP server token, so compare that change without the value.
    changes = [c[:3] if c[0] == "set secret" and c[2] == "MCP_HTTP_TOKEN" else c for c in changes]
    return sorted(json.dumps(change, sort_keys=True) for change in changes)


@pytest.fixture(params=list(SHELLS))
def shell(request):
    return request.param


@pytest.fixture
def sandbox(tmp_path):
    return Sandbox(tmp_path)


def test_ci_has_both_kinds_of_shell():
    if os.environ.get("CI"):
        assert "bash" in SHELLS and "pwsh" in SHELLS


def test_first_run_configures_azure_entra_and_github(sandbox, shell):
    succeed(sandbox.run(shell, zammad="https://zammad.example.com", storage=STORAGE_ID))
    state = sandbox.state()

    assert state["current"].endswith("8"), "the CLI's default subscription must be restored"
    test, prod = state["variables"]["test"], state["variables"]["prod"]
    assert test.keys() == prod.keys()
    assert test["AZURE_CLIENT_ID"] != prod["AZURE_CLIENT_ID"]
    assert test["ENTRA_CLIENT_ID"] != prod["ENTRA_CLIENT_ID"]
    assert test["DOCS_STORAGE_ACCOUNT_ID"] == STORAGE_ID
    assert test["ZAMMAD_URL"] == "https://zammad.example.com"
    assert not any("TOKEN" in name for name in test)

    tokens = [state["secrets"][stage]["MCP_HTTP_TOKEN"] for stage in ("test", "prod")]
    assert all(re.fullmatch("[0-9a-f]{64}", token) for token in tokens)
    assert tokens[0] != tokens[1]
    assert not any(token in str(state["calls"]) for token in tokens), "never on a command line"

    for environment in state["environments"].values():
        assert environment["branches"] == ["main"]
    assert "reviewers" not in state["environments"]["test"]["settings"]
    assert state["environments"]["prod"]["settings"]["reviewers"] == [
        {"type": "User", "id": 583231}
    ]

    deployments = state["deployments"]
    foundation = deployments["it-support-itsupport-foundation-eastus"]["parameters"]
    assert foundation["githubRepository"] == "Example-Org/it-support-agent"
    assert foundation["githubSubjectPrefix"] == "repo:Example-Org@1/it-support-agent@2"
    entra = deployments["it-support-itsupport-entra-eastus"]["parameters"]
    assert entra["grantAdminConsent"] is False
    assert [e["name"] for e in entra["environments"]] == ["test", "prod"]

    # Without the flag, the existing storage account is only read.
    assert state["containers"] == [ALL_DOCS]
    assert "it-support-itsupport-storage-access" not in deployments
    assert state["dependencyGraph"], "CI's dependency review needs it"


def test_second_run_changes_nothing(sandbox, shell):
    options = {"storage": STORAGE_ID, "grant_storage": True}
    succeed(sandbox.run(shell, **options))
    before = sandbox.state()
    before["changes"] = []
    sandbox.save(before)

    succeed(sandbox.run(shell, **options))
    after = sandbox.state()

    repeated = {"deploy", "set variable", "set secret"}  # idempotent upserts with unchanged content
    assert {change[0] for change in after["changes"]} <= repeated
    for key in ("groups", "environments", "variables", "secrets", "deployments", "containers"):
        assert after[key] == before[key], key


def test_identifiers_set_earlier_are_still_masked(sandbox, shell):
    succeed(sandbox.run(shell, zammad="https://zammad.example.com"))
    state = sandbox.state()
    state["secrets"] = {}
    sandbox.save(state)

    succeed(sandbox.run(shell))

    for stage, secrets in sandbox.state()["secrets"].items():
        variables = sandbox.state()["variables"][stage]
        assert secrets["ZAMMAD_URL"] == "https://zammad.example.com"
        assert secrets["AZURE_SUBSCRIPTION_ID"] == variables["AZURE_SUBSCRIPTION_ID"]
        assert "RESOURCE_PREFIX" not in secrets
    assert set(sandbox.state()["secrets"]) == {"test", "prod"}


def test_rerun_keeps_reviewers_added_by_hand(sandbox, shell):
    succeed(sandbox.run(shell))
    state = sandbox.state()
    state["environments"]["prod"]["settings"]["reviewers"].append({"type": "User", "id": 1})
    sandbox.save(state)

    succeed(sandbox.run(shell))

    assert len(sandbox.state()["environments"]["prod"]["settings"]["reviewers"]) == 2


def test_existing_storage_changes_only_with_the_flag(sandbox, shell):
    succeed(sandbox.run(shell, storage=STORAGE_ID, grant_storage=True, consent=True))
    state = sandbox.state()

    assert state["containers"] == [ALL_DOCS, "it-staff-documents"]
    access = state["deployments"]["it-support-itsupport-storage-access"]["parameters"]
    assert access["storageAccountName"] == "stdocsexample"
    assert len(access["searchPrincipalIds"]) == len(access["deployPrincipalIds"]) == 2
    entra = state["deployments"]["it-support-itsupport-entra-eastus"]["parameters"]
    assert entra["grantAdminConsent"] is True


def test_plan_mode_changes_nothing(sandbox, shell):
    succeed(sandbox.run(shell, plan=True, yes=False, storage=STORAGE_ID, grant_storage=True))

    assert sandbox.state()["changes"] == []


def test_refuses_resource_groups_it_did_not_create(sandbox, shell):
    state = sandbox.state()
    state["groups"]["rg-itsupport-test"] = {"repository": "someone/else"}
    sandbox.save(state)

    result = sandbox.run(shell)

    assert result.returncode != 0
    assert sandbox.state()["changes"] == []


@pytest.mark.parametrize(
    "options",
    [
        {"prefix": "Bad_Prefix"},
        {"zammad": "http://zammad.example.com"},
        {"storage": "stdocsexample"},
        {"grant_storage": True},
        {"retention": "7"},
    ],
)
def test_rejects_invalid_input_before_calling_anything(sandbox, shell, options):
    result = sandbox.run(shell, **options)

    assert result.returncode != 0
    assert sandbox.state()["calls"] == []


def bootstrapped_then_destroyed(sandbox, shell):
    succeed(sandbox.run(shell, storage=STORAGE_ID, grant_storage=True))
    state = sandbox.state()
    # The Destroy workflow deletes the environment resource groups.
    for stage in ("test", "prod"):
        del state["groups"][f"rg-itsupport-{stage}"]
    state["changes"] = []
    sandbox.save(state)
    return state


def test_cleanup_removes_what_bootstrap_added_outside_the_environments(sandbox, shell):
    state = bootstrapped_then_destroyed(sandbox, shell)
    account = STORAGE_ID.lower()
    someone_else = f"{account}/providers/Microsoft.Authorization/roleAssignments/other"
    elsewhere = next(
        principal
        for assignment, principal in state["roleAssignments"].items()
        if assignment.lower().startswith(account)
    )
    outside = f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.Authorization/roleAssignments/x"
    state["roleAssignments"].update({someone_else: "someone-else", outside: elsewhere})
    sandbox.save(state)

    succeed(sandbox.run(shell, cleanup=True, plan=True, yes=False))
    assert sandbox.state()["changes"] == []

    succeed(sandbox.run(shell, cleanup=True))
    after = sandbox.state()

    assert after["roleAssignments"] == {someone_else: "someone-else", outside: elsewhere}
    assert after["apps"] == after["adGroups"] == []
    assert after["groups"] == {}
    assert after["environments"] == after["variables"] == after["secrets"] == {}
    assert after["containers"] == state["containers"], "your documents stay"
    assert after["current"].endswith("8"), "the CLI's default subscription must be restored"

    after["changes"] = []
    sandbox.save(after)
    succeed(sandbox.run(shell, cleanup=True))
    assert sandbox.state()["changes"] == []


@pytest.mark.parametrize("problem", ["environment exists", "other repository", "never set up"])
def test_cleanup_refuses(sandbox, shell, problem):
    succeed(sandbox.run(shell))
    state = sandbox.state()
    state["changes"] = []
    if problem != "environment exists":
        state["groups"] = {}
    foundation = "it-support-itsupport-foundation-eastus"
    if problem == "other repository":
        state["deployments"][foundation]["parameters"]["githubRepository"] = "someone/else"
    if problem == "never set up":
        del state["deployments"][foundation]
    sandbox.save(state)

    result = sandbox.run(shell, cleanup=True)

    assert result.returncode != 0
    assert sandbox.state()["changes"] == []


@pytest.mark.skipif("bash" not in SHELLS or len(SHELLS) < 2, reason="needs bash and PowerShell")
def test_both_scripts_make_the_same_changes(tmp_path):
    options = {
        "storage": STORAGE_ID,
        "grant_storage": True,
        "zammad": "https://zammad.example.com",
        "retention": "90",
    }
    changes, removals = [], []
    for name in ("bash", next(s for s in SHELLS if s != "bash")):
        sandbox = Sandbox(tmp_path / name)
        succeed(sandbox.run(name, **options))
        changes.append(normalized(sandbox.state()["changes"]))

        state = sandbox.state()
        for stage in ("test", "prod"):
            del state["groups"][f"rg-itsupport-{stage}"]
        state["changes"] = []
        sandbox.save(state)
        succeed(sandbox.run(name, cleanup=True))
        removals.append(sandbox.state()["changes"])

    assert changes[0] == changes[1]
    assert removals[0] == removals[1]
