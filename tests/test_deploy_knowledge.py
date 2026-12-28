import datetime as dt

import deploy_knowledge
import load_samples
import pytest
from azure_rest import AzureError, redact


def definition(hns):
    return deploy_knowledge.knowledge_source_definition(
        "ks", "d", "docs", "/subscriptions/s/id", "identity", "https://openai", "embedding", hns
    )["azureBlobParameters"]


@pytest.mark.parametrize(
    ("hns", "options"), [(False, ["rbacScope"]), (True, ["userIds", "groupIds"])]
)
def test_knowledge_source_ingests_permissions(hns, options):
    parameters = definition(hns)

    assert parameters["isADLSGen2"] is hns
    assert parameters["ingestionParameters"]["ingestionPermissionOptions"] == options
    assert parameters["connectionString"] == "ResourceId=/subscriptions/s/id;"


def index(option="enabled", filters=("rbacScope",)):
    fields = [{"name": name, "permissionFilter": name} for name in filters]
    return {"permissionFilterOption": option, "fields": [{"name": "id"}, *fields]}


@pytest.mark.parametrize(
    ("candidate", "hns", "problems"),
    [
        (index(), False, 0),
        (index(filters=("userIds", "groupIds")), True, 0),
        (index(option="disabled"), False, 1),
        (index(option=None), False, 1),
        (index(filters=()), False, 1),
        (index(), True, 2),
        ({}, False, 2),
    ],
)
def test_an_index_without_permission_filtering_is_rejected(candidate, hns, problems):
    assert len(deploy_knowledge.missing_permission_filters(candidate, hns)) == problems


def test_only_an_indexer_run_from_this_deployment_counts():
    since = dt.datetime(2026, 1, 1, 12, tzinfo=dt.UTC)

    def status(value, end):
        return {"lastResult": {"status": value, "endTime": end}}

    finished = deploy_knowledge.indexer_finished
    assert finished({}, since) is None
    assert finished(status("inProgress", None), since) is None
    assert finished(status("success", "2026-01-01T11:00:00.000Z"), since) is None
    assert finished(status("success", "2026-01-01T12:05:00.123Z"), since)["status"] == "success"


def test_logs_never_show_identifiers():
    text = redact(
        "Forbidden on /subscriptions/0f0f0f0f-1111-2222-3333-444444444444/resourceGroups/rg/x "
        "for 0f0f0f0f-1111-2222-3333-444444444444 at https://acct.blob.core.windows.net/c/a.md."
        " Token eyJ0eXAi.eyJhdWQi.c2ln"
    )

    assert text == "Forbidden on <resource-id> for <guid> at <blob-url> Token <token>"


def test_only_changed_sample_documents_are_uploaded(monkeypatch, tmp_path):
    blobs = {}

    def fake_request(method, url, token, *, data=None, headers=None, **_):
        if method == "HEAD":
            if url not in blobs:
                raise AzureError("not found", 404)
            return 200, {"Content-MD5": blobs[url]}, b""
        blobs[url] = headers["x-ms-blob-content-md5"]
        return 201, {}, b""

    monkeypatch.setattr(load_samples, "request", fake_request)
    document = tmp_path / "guide.md"
    document.write_text("first")

    assert load_samples.upload("acct", "docs", document, "t") is True
    assert load_samples.upload("acct", "docs", document, "t") is False
    document.write_text("second")
    assert load_samples.upload("acct", "docs", document, "t") is True
    assert list(blobs) == ["https://acct.blob.core.windows.net/docs/guide.md"]
