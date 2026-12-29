"""Creates the Foundry IQ knowledge sources and knowledge base. Safe to run again.

These objects exist only in the Azure AI Search data plane; they have no Bicep resource type.
"""

import argparse
import datetime as dt
import json
import os
import sys
import time

from azure_rest import AzureError, az, get_token, json_request, request

SEARCH_API = "2026-10-01"
KNOWLEDGE_BASE_DESCRIPTION = "IT policies and operational procedures."
# (knowledge source name, container setting, description the knowledge base uses to pick sources)
SOURCES = (
    ("ks-all-employees", "all", "IT policies, guides and procedures for all employees."),
    ("ks-it-staff", "it", "Restricted procedures and runbooks for IT staff."),
)
IDENTITY_TYPE = "#Microsoft.Azure.Search.DataUserAssignedIdentity"


def knowledge_source_definition(
    name: str,
    description: str,
    container: str,
    storage_id: str,
    identity_id: str,
    openai_endpoint: str,
    embedding_deployment: str,
    hns: bool,
) -> dict:
    identity = {"@odata.type": IDENTITY_TYPE, "userAssignedIdentity": identity_id}
    return {
        "name": name,
        "kind": "azureBlob",
        "description": description,
        "azureBlobParameters": {
            # No trailing ";": the indexer copies it into each document's rbacScope, which then
            # matches no container, and every user gets no results.
            "connectionString": f"ResourceId={storage_id}",
            "containerName": container,
            "isADLSGen2": hns,
            "ingestionParameters": {
                "identity": identity,
                "embeddingModel": {
                    "kind": "azureOpenAI",
                    "azureOpenAIParameters": {
                        "resourceUri": openai_endpoint,
                        "deploymentId": embedding_deployment,
                        "modelName": embedding_deployment,
                        "authIdentity": identity,
                    },
                },
                "disableImageVerbalization": True,
                "contentExtractionMode": "minimal",
                # Without hierarchical namespace there are no ACLs, only container-level access.
                "ingestionPermissionOptions": ["userIds", "groupIds"] if hns else ["rbacScope"],
                "ingestionSchedule": {"interval": "P1D"},
            },
        },
    }


def knowledge_base_definition(
    name: str, sources: list[str], identity_id: str, openai_endpoint: str, chat_deployment: str
) -> dict:
    return {
        "name": name,
        "description": KNOWLEDGE_BASE_DESCRIPTION,
        "knowledgeSources": [{"name": source} for source in sources],
        "models": [
            {
                "kind": "azureOpenAI",
                "azureOpenAIParameters": {
                    "resourceUri": openai_endpoint,
                    "deploymentId": chat_deployment,
                    "modelName": chat_deployment,
                    "authIdentity": {
                        "@odata.type": IDENTITY_TYPE,
                        "userAssignedIdentity": identity_id,
                    },
                },
            }
        ],
        "retrievalReasoningEffort": {"kind": "low"},
        "outputMode": "extractiveData",
    }


def missing_permission_filters(index: dict, hns: bool) -> list[str]:
    """Returns why the index doesn't filter results by user, or an empty list if it does."""
    problems = []
    if str(index.get("permissionFilterOption", "")).lower() != "enabled":
        problems.append("permission filtering is off")
    present = {field.get("permissionFilter") for field in index.get("fields", [])}
    for expected in ("userIds", "groupIds") if hns else ("rbacScope",):
        if expected not in present:
            problems.append(f"no {expected} permission filter field")
    return problems


def indexer_finished(status: dict, since: dt.datetime) -> dict | None:
    """Returns the last indexer result once a run that ended after `since` has finished."""
    last = status.get("lastResult") or {}
    if last.get("status") in (None, "inProgress") or not last.get("endTime"):
        return None
    return last if dt.datetime.fromisoformat(last["endTime"]) >= since else None


class Search:
    def __init__(self, endpoint: str, token: str):
        self.endpoint = endpoint.rstrip("/")
        self.token = token

    def url(self, path: str) -> str:
        return f"{self.endpoint}/{path}?api-version={SEARCH_API}"

    def get(self, path: str, **kwargs) -> dict:
        return json_request("GET", self.url(path), self.token, **kwargs)

    def put(self, path: str, body: dict) -> None:
        # A new role assignment can take several minutes to reach the search service.
        request(
            "PUT",
            self.url(path),
            self.token,
            body=body,
            headers={"Prefer": "return=representation"},
            retry_statuses=(403,),
            attempts=20,
            delay=30,
        )

    def delete(self, path: str) -> None:
        try:
            request("DELETE", self.url(path), self.token)
        except AzureError as error:
            if error.status != 404:
                raise

    def run_indexer(self, name: str) -> None:
        try:
            request("POST", self.url(f"indexers('{name}')/search.run"), self.token, data=b"")
        except AzureError as error:
            if error.status != 409:  # 409: a run is already in progress.
                raise

    def index_until_successful(self, indexer: str, since: dt.datetime, attempts: int = 3) -> None:
        for attempt in range(1, attempts + 1):
            deadline = time.monotonic() + 1200
            while True:
                status = self.get(f"indexers('{indexer}')/search.status")
                if last := indexer_finished(status, since):
                    break
                if time.monotonic() > deadline:
                    raise AzureError(f"Indexer {indexer} didn't finish within 20 minutes.")
                time.sleep(15)
            if last["status"] == "success" and not last.get("itemsFailed"):
                return
            # Indexer error messages name documents, and workflow logs may be public.
            codes = sorted({str(e.get("statusCode")) for e in last.get("errors") or []})
            print(
                f"Indexer {indexer} attempt {attempt}: {last['status']}, "
                f"{last.get('itemsFailed', 0)} failed items, status codes {codes or 'none'}. "
                "The indexer's execution history in the Azure portal has the details."
            )
            if attempt < attempts:
                time.sleep(60)
                since = dt.datetime.now(dt.UTC)
                self.run_indexer(indexer)
        raise AzureError(f"Indexer {indexer} failed. See the messages above.")

    def document_count(self, index: str, attempts: int = 10) -> int:
        # Statistics lag behind indexing by a short while.
        for attempt in range(1, attempts + 1):
            count = self.get(f"indexes('{index}')/search.stats").get("documentCount", 0)
            if count or attempt == attempts:
                return count
            time.sleep(30)
        return 0


def storage_settings(storage_id: str, containers: dict[str, str]) -> bool:
    """Checks the containers exist and returns whether hierarchical namespace is on."""
    hns = az(
        "storage", "account", "show", "--ids", storage_id, "--query", "isHnsEnabled", "-o", "tsv"
    )
    # container-rm takes only the resource group from an ID, not the subscription.
    subscription = storage_id.split("/")[2]
    for container in containers.values():
        exists = az(
            "storage",
            "container-rm",
            "exists",
            "--storage-account",
            storage_id,
            "--name",
            container,
            "--subscription",
            subscription,
            "--query",
            "exists",
            "-o",
            "tsv",
        )
        if exists.lower() != "true":
            raise AzureError(
                f"Container {container} doesn't exist. Create it, or run scripts/bootstrap with "
                "the option that grants access to your existing storage account."
            )
    return hns.lower() == "true"


def deploy(outputs: dict, containers: dict[str, str], rebuild: bool) -> None:
    value = {name: item["value"] for name, item in outputs.items()}
    search = Search(value["searchEndpoint"], get_token("https://search.azure.com"))
    knowledge_base = value["knowledgeBaseName"]
    hns = storage_settings(value["documentStorageAccountId"], containers)

    search.get("knowledgesources", retry_statuses=(403,), attempts=20, delay=30)
    if rebuild:
        search.delete(f"knowledgebases('{knowledge_base}')")
        for name, _, _ in SOURCES:
            search.delete(f"knowledgesources('{name}')")

    counts = {}
    for name, container_key, description in SOURCES:
        since = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
        definition = knowledge_source_definition(
            name,
            description,
            containers[container_key],
            value["documentStorageAccountId"],
            value["searchIdentityId"],
            value["openAiEndpoint"],
            value["embeddingDeploymentName"],
            hns,
        )
        search.put(f"knowledgesources('{name}')", definition)
        created = search.get(f"knowledgesources('{name}')")["azureBlobParameters"][
            "createdResources"
        ]
        problems = missing_permission_filters(search.get(f"indexes('{created['index']}')"), hns)
        if problems:
            # Fail closed: nothing may retrieve content that isn't filtered by user.
            search.delete(f"knowledgebases('{knowledge_base}')")
            raise AzureError(f"Knowledge source {name}: {', '.join(problems)}.")
        search.run_indexer(created["indexer"])
        search.index_until_successful(created["indexer"], since)
        counts[name] = search.document_count(created["index"])
        print(f"Knowledge source {name}: {counts[name]} indexed chunks, permission filtering on.")
        if not counts[name]:
            print(f"::warning::Knowledge source {name} has no documents.")
    if not any(counts.values()):
        raise AzureError(
            "No documents were indexed. Check the containers and their role assignments."
        )

    definition = knowledge_base_definition(
        knowledge_base,
        list(counts),
        value["searchIdentityId"],
        value["openAiEndpoint"],
        value["chatDeploymentName"],
    )
    search.put(f"knowledgebases('{knowledge_base}')", definition)
    print(f"Knowledge base {knowledge_base} is ready.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--outputs", required=True, help="JSON outputs of the main.bicep deployment"
    )
    parser.add_argument(
        "--all-container",
        default=os.environ.get("DOCS_CONTAINER_ALL", "policies-and-operational-procedures"),
    )
    parser.add_argument(
        "--it-container", default=os.environ.get("DOCS_CONTAINER_IT", "it-staff-documents")
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="delete and recreate, for example after removing files",
    )
    args = parser.parse_args(argv)
    with open(args.outputs, encoding="utf-8") as file:
        outputs = json.load(file)
    try:
        deploy(outputs, {"all": args.all_container, "it": args.it_container}, args.rebuild)
    except AzureError as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
