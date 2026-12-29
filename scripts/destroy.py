"""Deletes one environment's resource group, only if this repository created everything in it.

The shared group (identities and registry), the Entra app registrations, the GitHub environments and
your own storage account stay; see the README.

Usage: python3 scripts/destroy.py --stage test [--confirm "destroy test"]
Reads RESOURCE_PREFIX, GITHUB_REPOSITORY and DOCS_STORAGE_ACCOUNT_ID.
"""

import argparse
import json
import os
from collections import Counter

from azure_rest import az

# Azure creates these alongside our resources, without our tags.
COMPANIONS = {
    "microsoft.alertsmanagement/smartdetectoralertrules": lambda p: p.get("scope") or [None],
    "microsoft.eventgrid/systemtopics": lambda p: [p.get("source")],
}
PERIMETERS = "microsoft.network/networksecurityperimeters"
PERIMETER_API = "2026-05-01"


def ours(tags: dict | None, repository: str) -> bool:
    tags = tags or {}
    return (
        tags.get("createdBy") == "it-support-agent"
        and tags.get("repository", "").lower() == repository.lower()
    )


def is_companion(resource: dict, group_id: str) -> bool:
    targets = COMPANIONS.get(resource["type"].lower())
    if not targets:
        return False
    properties = json.loads(
        az("resource", "show", "--ids", resource["id"], "--query", "properties", "--output", "json")
    )
    inside = group_id.lower() + "/"
    return all(str(target or "").lower().startswith(inside) for target in targets(properties or {}))


def remove_perimeter_associations(resources: list) -> None:
    """A perimeter with associations can't be deleted, which would fail the group deletion."""
    for perimeter in resources:
        if perimeter["type"].lower() != PERIMETERS:
            continue
        url = f"{perimeter['id']}/resourceAssociations?api-version={PERIMETER_API}"
        associations = json.loads(az("rest", "--method", "get", "--url", url, "--output", "json"))
        for association in associations.get("value", []):
            az(
                "rest", "--method", "delete",
                "--url", f"{association['id']}?api-version={PERIMETER_API}",
            )  # fmt: skip


def destroy(stage: str, confirm: str, prefix: str, repository: str, docs_account: str) -> None:
    name = f"rg-{prefix}-{stage}"
    if az("group", "exists", "--name", name) != "true":
        print(f"The {stage} resource group doesn't exist. Nothing to delete.")
        return
    group = json.loads(az("group", "show", "--name", name, "--output", "json"))
    if not ours(group.get("tags"), repository):
        raise SystemExit(
            f"Refusing to delete the {stage} resource group: it isn't tagged as created by this "
            "repo."
        )
    if docs_account.lower().startswith(group["id"].lower() + "/"):
        raise SystemExit("Refusing to delete: your document storage account is in this group.")
    resources = json.loads(az("resource", "list", "--resource-group", name, "--output", "json"))
    foreign = [
        r
        for r in resources
        if not ours(r.get("tags"), repository) and not is_companion(r, group["id"])
    ]

    print(f"The {stage} resource group holds:")
    for kind, count in sorted(Counter(r["type"] for r in resources).items()):
        print(f"  {count} x {kind}")
    if foreign:
        kinds = ", ".join(sorted({r["type"] for r in foreign}))
        raise SystemExit(
            f"Refusing to delete: this repo didn't create some resources ({kinds}). Move them out "
            "first."
        )
    if not confirm:
        print(f'\nNothing was deleted. To delete, run again and type "destroy {stage}".')
        return
    if confirm != f"destroy {stage}":
        raise SystemExit(f'Nothing was deleted: type "destroy {stage}" to confirm.')

    remove_perimeter_associations(resources)
    az("group", "delete", "--name", name, "--yes")
    print(
        f"\nDeleted the {stage} resource group. The shared group, Entra app registrations and "
        "GitHub environments remain; see Cleanup in the README."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, choices=["test", "prod"])
    parser.add_argument("--confirm", default="")
    args = parser.parse_args()
    missing = [n for n in ("RESOURCE_PREFIX", "GITHUB_REPOSITORY") if not os.environ.get(n)]
    if missing:
        raise SystemExit(f"Missing environment variables: {', '.join(missing)}")
    destroy(
        args.stage,
        args.confirm.strip(),
        os.environ["RESOURCE_PREFIX"],
        os.environ["GITHUB_REPOSITORY"],
        os.environ.get("DOCS_STORAGE_ACCOUNT_ID", ""),
    )


if __name__ == "__main__":
    main()
