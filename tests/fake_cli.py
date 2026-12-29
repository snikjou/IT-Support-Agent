"""Stand-in for the az, gh and git commands the bootstrap scripts call.

State lives in the JSON file named by FAKE_STATE. Deployment parameters and queried outputs are
checked against the real Bicep templates, so a script that drifts from them fails.
"""

import json
import os
import re
import sys
from pathlib import Path

GUID = "00000000-0000-0000-0000-{:012d}"


class Failure(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def option(args, name):
    return args[args.index(name) + 1] if name in args else None


def template_parameters(template):
    declared = {}
    for match in re.finditer(r"^param (\w+) [^\n=]+(=)?", Path(template).read_text(), re.MULTILINE):
        declared[match.group(1)] = match.group(2) is None
    return declared


def read_parameters(args):
    path = option(args, "--parameters")
    if not path.startswith("@"):
        raise Failure("parameters must be passed as a file")
    document = json.loads(Path(path[1:]).read_text())
    values = {name: entry["value"] for name, entry in document["parameters"].items()}
    declared = template_parameters(option(args, "--template-file"))
    unknown = set(values) - set(declared)
    missing = {name for name, required in declared.items() if required} - set(values)
    if unknown or missing:
        raise Failure(f"parameter mismatch: unknown={unknown} missing={missing}")
    return values


def outputs_for(template, values):
    if template.endswith("foundation.bicep"):
        outputs = {"suffix": "abc123", "registryName": "critsupportabc123"}
        kinds = ("DeployClientId", "DeployPrincipalId", "WebPrincipalId", "SearchPrincipalId")
        for index, stage in enumerate(("test", "prod")):
            for offset, kind in enumerate(kinds):
                outputs[stage + kind] = GUID.format(10 * (index + 1) + offset)
            outputs[stage + "DefaultDomain"] = f"{stage}-env.example.azurecontainerapps.io"
    elif template.endswith("entra.bicep"):
        outputs = {
            "testClientId": GUID.format(31),
            "prodClientId": GUID.format(32),
            "usersGroupId": GUID.format(33),
            "itStaffGroupId": GUID.format(34),
        }
    else:
        outputs = {}
    declared = set(re.findall(r"^output (\w+) ", Path(template).read_text(), re.MULTILINE))
    if set(outputs) - declared:
        raise Failure(f"{template} lacks outputs {set(outputs) - declared}")
    return outputs


def az(state, args, changed):
    command = " ".join(args[: next((i for i, a in enumerate(args) if a.startswith("-")), None)])
    if command == "account show":
        query = option(args, "--query")
        values = {"tenantId": GUID.format(2), "name": "Test subscription", "id": state["current"]}
        return values[query]
    if command == "account set":
        state["current"] = option(args, "--subscription")
        return ""
    if command == "group exists":
        return "true" if option(args, "--name") in state["groups"] else "false"
    if command == "group show":
        return state["groups"][option(args, "--name")].get("repository", "")
    if command == "group delete":
        del state["groups"][option(args, "--name")]
        changed(["delete group", option(args, "--name")])
        return ""
    if command == "role assignment list":
        return "\n".join(f"{p}\t{i}" for i, p in state["roleAssignments"].items())
    if command == "role assignment delete":
        del state["roleAssignments"][option(args, "--ids")]
        changed(["delete role assignment", option(args, "--ids")])
        return ""
    directory = re.fullmatch(r"ad (app|group) (show|delete)", command)
    if directory:
        kind, verb = directory.groups()
        identifier = option(args, "--id" if kind == "app" else "--group")
        objects = state["apps" if kind == "app" else "adGroups"]
        if identifier not in objects:
            raise Failure("Resource does not exist", 3)
        if verb == "delete":
            objects.remove(identifier)
            changed([f"delete {kind}", identifier])
        return "{}"
    if command == "storage account show":
        return "false"
    if command == "storage container-rm exists":
        return "true" if option(args, "--name") in state["containers"] else "false"
    if command == "storage container-rm create":
        state["containers"].append(option(args, "--name"))
        changed(["create container", option(args, "--name")])
        return ""
    if command == "provider show":
        return state["providers"].get(option(args, "--namespace"), "NotRegistered")
    if command == "provider register":
        state["providers"][option(args, "--namespace")] = "Registered"
        changed(["register provider", option(args, "--namespace")])
        return ""
    if command == "ad sp show":
        if option(args, "--id") not in state["servicePrincipals"]:
            raise Failure("Resource does not exist", 3)
        return "{}"
    if command == "ad sp create":
        state["servicePrincipals"].append(option(args, "--id"))
        changed(["create service principal", option(args, "--id")])
        return ""
    if command == "deployment sub what-if":
        read_parameters(args)
        return "Resource changes: ..."
    if command in ("deployment sub create", "deployment group create"):
        template = option(args, "--template-file")
        values = read_parameters(args)
        name = option(args, "--name")
        state["deployments"][name] = {
            "parameters": values,
            "outputs": outputs_for(template, values),
        }
        if template.endswith("foundation.bicep"):
            for scope in ("shared", "test", "prod"):
                group = f"rg-{values['prefix']}-{scope}"
                state["groups"][group] = {"repository": values["githubRepository"]}
        if template.endswith("entra.bicep"):
            outputs = state["deployments"][name]["outputs"]
            state["apps"] = [outputs["testClientId"], outputs["prodClientId"]]
            state["adGroups"] = [outputs["usersGroupId"], outputs["itStaffGroupId"]]
        if template.endswith("existing-storage-access.bicep"):
            state["roleAssignments"].update(storage_grants(args, values))
        changed(["deploy", option(args, "--resource-group"), name, template, values])
        return ""
    if command == "deployment sub show":
        deployment = state["deployments"].get(option(args, "--name"))
        if deployment is None:
            raise Failure("DeploymentNotFound", 3)
        query = option(args, "--query")
        if query is None:
            return "{}"
        pattern = r"properties\.(outputs|parameters)\.(\w+)\.value"
        section, name = re.fullmatch(pattern, query).groups()
        return deployment[section][name]
    raise Failure(f"unexpected az command: {command}")


def storage_grants(args, values):
    """The role assignments existing-storage-access.bicep makes, as {id: principal}."""
    account = (
        f"/subscriptions/{option(args, '--subscription')}/resourceGroups/"
        f"{option(args, '--resource-group')}/providers/Microsoft.Storage/storageAccounts/"
        f"{values['storageAccountName']}"
    )
    all_staff, it_staff = (
        f"{account}/blobServices/default/containers/{values[name]}"
        for name in ("allStaffContainer", "itStaffContainer")
    )
    grants = [(p, account) for p in values["deployPrincipalIds"]]
    grants += [(p, s) for p in values["searchPrincipalIds"] for s in (all_staff, it_staff)]
    grants += [(values["usersGroupId"], all_staff)]
    grants += [(values["itStaffGroupId"], s) for s in (all_staff, it_staff)]
    return {f"{s}/providers/Microsoft.Authorization/roleAssignments/{p}": p for p, s in grants}


def gh_api(state, args, changed):
    method = option(args, "--method") or "GET"
    path = next(a for a in args if a.startswith(("repos/", "users/")) or a == "user")
    query = option(args, "--jq")
    if path == "user":
        return "octocat"
    if path.startswith("users/"):
        return "583231"
    if path.endswith("/actions/oidc/customization/sub"):
        return {".use_default": "true", ".sub_claim_prefix": state["subjectPrefix"]}[query]
    if path.endswith("/actions/permissions"):
        return "true"
    variables = re.fullmatch(r"repos/[^/]+/[^/]+/environments/(\w+)/variables\?per_page=30", path)
    if variables:
        items = state["variables"].get(variables.group(1), {}).items()
        return "\n".join(f"{name}\t{value}" for name, value in items)
    if path.endswith("/private-vulnerability-reporting"):
        state["privateReporting"] = True
        return ""
    if path.endswith("/vulnerability-alerts"):
        state["dependencyGraph"] = True
        return ""
    secret = re.fullmatch(r"repos/[^/]+/[^/]+/environments/(\w+)/secrets/(\w+)", path)
    if secret:
        if secret.group(2) not in state["secrets"].get(secret.group(1), {}):
            raise Failure("gh: Not Found (HTTP 404)")
        return "{}"
    match = re.fullmatch(
        r"repos/[^/]+/[^/]+/environments/(\w+)(/deployment-branch-policies)?", path
    )
    name, policies = match.group(1), match.group(2)
    environment = state["environments"].get(name)
    if method == "PUT":
        body = json.loads(Path(option(args, "--input")).read_text())
        branches = environment["branches"] if environment else []
        state["environments"][name] = {"settings": body, "branches": branches}
        changed(["put environment", name, body])
        return ""
    if environment is None:
        raise Failure("gh: Not Found (HTTP 404)")
    if method == "DELETE":
        for section in ("environments", "variables", "secrets"):
            state[section].pop(name, None)
        changed(["delete environment", name])
        return ""
    if method == "POST":
        branch = next(a for a in args if a.startswith("name=")).split("=", 1)[1]
        environment["branches"].append(branch)
        changed(["add branch policy", name, branch])
        return ""
    if policies:
        return "\n".join(environment["branches"])
    settings = environment["settings"]
    if query == ".deployment_branch_policy.custom_branch_policies":
        return "true" if settings["deployment_branch_policy"]["custom_branch_policies"] else "false"
    if query == ".protection_rules[].type":
        rules = ["required_reviewers"] if settings.get("reviewers") else []
        return "\n".join([*rules, "branch_policy"])
    return "{}"


def gh(state, args, changed):
    if args[:2] == ["repo", "view"]:
        field = option(args, "--json")
        return {"nameWithOwner": state["repository"], "viewerPermission": "ADMIN"}[field]
    if args[0] == "api":
        return gh_api(state, args[1:], changed)
    if args[:2] == ["variable", "get"]:
        value = state["variables"].get(option(args, "--env"), {}).get(args[2])
        if value is None:
            raise Failure("variable not found")
        return value
    if args[:2] in (["variable", "set"], ["secret", "set"]):
        kind, environment = args[0], option(args, "--env")
        env_file = option(args, "--env-file")
        if env_file:
            lines = Path(env_file).read_text(encoding="utf-8").splitlines()
            pairs = [line.split("=", 1) for line in lines]
        else:
            value = option(args, "--body")
            if value is None:  # like gh, read it from standard input
                value = sys.stdin.read().strip()
            pairs = [(args[2], value)]
        for name, value in pairs:
            state[f"{kind}s"].setdefault(environment, {})[name] = value
            changed([f"set {kind}", environment, name, value])
        return ""
    raise Failure(f"unexpected gh command: {args}")


def git(state, args, changed):
    if args == ["remote", "get-url", "origin"]:
        return f"git@github.com:{state['repository']}.git"
    raise Failure(f"unexpected git command: {args}")


def main():
    tool, args = sys.argv[1], sys.argv[2:]
    path = Path(os.environ["FAKE_STATE"])
    state = json.loads(path.read_text())
    state["calls"].append([tool, *args])
    try:
        output = {"az": az, "gh": gh, "git": git}[tool](state, args, state["changes"].append)
    except Failure as failure:
        path.write_text(json.dumps(state))
        print(failure, file=sys.stderr)
        sys.exit(failure.code)
    path.write_text(json.dumps(state))
    if output:
        print(output)


if __name__ == "__main__":
    main()
