"""Rollback, destroy and the server trace check, with the Azure calls faked."""

import json

import check_traces
import destroy
import pytest
import rollback
from azure_rest import AzureError

DIGEST = "sha256:" + "a" * 64
OLD_DIGEST = "sha256:" + "b" * 64
OUTPUTS = {"projectEndpoint": "https://x/api/projects/p", "webAppName": "ca-web"}


@pytest.fixture
def app(monkeypatch):
    """A container app and an agent with versions 1 and 2, serving 2."""
    state = {
        "image": f"reg.example/web@{DIGEST}",
        "latest": "rev-1",
        "ready": "rev-1",
        "unready": set(),
        "pinned": [],
        "updates": [],
    }

    def az(*args):
        if args[:2] == ("containerapp", "update"):
            image = args[args.index("--image") + 1]
            state["updates"].append(image)
            state["image"] = image
            state["latest"] = f"rev-{len(state['updates']) + 1}"
            if image.partition("@")[2] not in state["unready"]:
                state["ready"] = state["latest"]
            return ""
        return json.dumps({key: state[key] for key in ("image", "latest", "ready")})

    def call(method, url, **_):
        if "/versions/" in url:
            if url.split("/versions/")[1].split("?")[0] not in ("1", "2"):
                raise AzureError("GET failed", 404)
            return {}
        rules = [{"agent_version": "2"}]
        return {"agent_endpoint": {"version_selector": {"version_selection_rules": rules}}}

    monkeypatch.setattr(rollback, "az", az)
    monkeypatch.setattr(rollback, "DELAY", 0)
    monkeypatch.setattr(rollback, "ATTEMPTS", 2)
    monkeypatch.setattr(rollback.deploy_agent, "_call", call)
    monkeypatch.setattr(
        rollback.deploy_agent, "pin_version", lambda _, version: state["pinned"].append(version)
    )
    return state


def test_rollback_restores_the_image_and_pins_the_agent_version(app):
    summary = rollback.roll_back(OUTPUTS, "rg", OLD_DIGEST, "1")

    assert app["updates"] == [f"reg.example/web@{OLD_DIGEST}"]
    assert app["pinned"] == ["1"]
    assert f"`{DIGEST}` -> `{OLD_DIGEST}`" in summary
    assert "`2` -> `1`" in summary
    assert summary.isascii()  # Windows consoles can't print other characters when piped.


@pytest.mark.parametrize(
    ("digest", "version"), [(OLD_DIGEST, "7"), ("latest", "1"), (OLD_DIGEST, "1; rm")]
)
def test_rollback_changes_nothing_for_an_unknown_target(app, digest, version):
    with pytest.raises(SystemExit):
        rollback.roll_back(OUTPUTS, "rg", digest, version)

    assert not app["updates"]
    assert not app["pinned"]


def test_an_image_that_never_becomes_ready_is_reverted(app):
    app["unready"] = {OLD_DIGEST}

    with pytest.raises(SystemExit, match="previous one is back"):
        rollback.roll_back(OUTPUTS, "rg", OLD_DIGEST, "1")

    assert app["image"] == f"reg.example/web@{DIGEST}"
    assert not app["pinned"]


GROUP = "/subscriptions/s/resourceGroups/rg-x-test"
TAGS = {"createdBy": "it-support-agent", "repository": "Octo/Repo"}


def resource(kind, tags=TAGS, name="r"):
    return {"id": f"{GROUP}/providers/{kind}/{name}", "type": kind, "tags": tags}


@pytest.fixture
def cloud(monkeypatch):
    state = {
        "group": {"id": GROUP, "tags": TAGS},
        "resources": [resource("Microsoft.Search/searchServices")],
        "properties": {},
        "deleted": [],
    }

    def az(*args):
        match args[:2]:
            case ("group", "exists"):
                return "true"
            case ("group", "show"):
                return json.dumps(state["group"])
            case ("resource", "list"):
                return json.dumps(state["resources"])
            case ("resource", "show"):
                return json.dumps(state["properties"])
            case ("rest", "--method"):
                if args[2] == "get":
                    return json.dumps({"value": [{"id": args[4].split("?")[0] + "/a1"}]})
                state["deleted"].append("association")
                return ""
            case ("group", "delete"):
                state["deleted"].append(args[args.index("--name") + 1])
                return ""
        raise AssertionError(args)

    monkeypatch.setattr(destroy, "az", az)
    return state


def run_destroy(confirm="destroy test", docs=""):
    destroy.destroy("test", confirm, "x", "octo/repo", docs)


def test_destroy_deletes_only_after_the_typed_confirmation(cloud):
    cloud["resources"].append(resource("Microsoft.Network/networkSecurityPerimeters"))

    run_destroy(confirm="")
    with pytest.raises(SystemExit, match="to confirm"):
        run_destroy(confirm="destroy prod")
    assert not cloud["deleted"]

    run_destroy()
    assert cloud["deleted"] == ["association", "rg-x-test"]


def test_destroy_allows_companions_that_azure_creates(cloud):
    cloud["resources"].append(resource("Microsoft.EventGrid/systemTopics", tags=None))
    cloud["properties"] = {"source": f"{GROUP}/providers/Microsoft.Storage/storageAccounts/st"}

    run_destroy()

    assert cloud["deleted"] == ["rg-x-test"]


@pytest.mark.parametrize(
    ("change", "docs"),
    [
        (lambda c: c["group"].update(tags={"repository": "octo/repo"}), ""),
        (lambda c: c["resources"].append(resource("Microsoft.Web/sites", tags=None)), ""),
        (
            lambda c: (
                c["resources"].append(resource("Microsoft.EventGrid/systemTopics", tags=None)),
                c["properties"].update(source="/subscriptions/s/resourceGroups/other/x"),
            ),
            "",
        ),
        (lambda c: None, f"{GROUP}/providers/Microsoft.Storage/storageAccounts/mine"),
    ],
    ids=["untagged-group", "foreign-resource", "foreign-topic", "your-storage"],
)
def test_destroy_refuses_to_delete_what_it_didnt_create(cloud, change, docs):
    change(cloud)

    with pytest.raises(SystemExit, match="Refusing"):
        run_destroy(docs=docs)

    assert not cloud["deleted"]


@pytest.mark.parametrize(
    ("connected", "rows", "failure"),
    [
        (False, 0, None),
        (False, 3, "sent traces"),
        (True, 0, "is connected to Application Insights"),
    ],
    ids=["no-export", "server-traces", "connected"],
)
def test_the_deploy_fails_when_agent_service_exports_traces(
    monkeypatch, tmp_path, connected, rows, failure
):
    group = "/subscriptions/s/resourceGroups/rg"
    outputs = {
        "projectId": f"{group}/providers/Microsoft.CognitiveServices/accounts/a/projects/p",
        "projectEndpoint": "https://x/api/projects/p",
        "appInsightsName": "appi",
        "zammadMcpName": "",
    }
    path = tmp_path / "outputs.json"
    path.write_text(json.dumps({name: {"value": value} for name, value in outputs.items()}))
    connection = {"properties": {"category": "AppInsights" if connected else "CognitiveSearch"}}

    def request(method, url, token, body=None, **_):
        if "/connections?" in url:
            return {"value": [], "nextLink": "https://next-page"}
        if url == "https://next-page":
            return {"value": [connection]}
        if "/responses?" in url:
            return {"status": "completed"}
        if url.endswith("/query"):
            return {"tables": [{"rows": [[rows]]}]}
        return {"properties": {"WorkspaceResourceId": "/w", "customerId": "id"}}

    monkeypatch.setattr(check_traces, "json_request", request)
    monkeypatch.setattr(check_traces, "get_token", lambda _: "token")
    monkeypatch.setattr(check_traces.time, "sleep", lambda _: None)
    monkeypatch.setattr(check_traces, "WAIT_SECONDS", 0.05)
    monkeypatch.setattr("sys.argv", ["check_traces.py", "--outputs", str(path)])

    if failure:
        with pytest.raises(SystemExit, match=failure):
            check_traces.main()
    else:
        check_traces.main()
