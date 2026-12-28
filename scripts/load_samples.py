"""Uploads the fictional sample documents, one folder per audience. Skips unchanged files."""

import argparse
import base64
import hashlib
import json
import os
import sys
import urllib.parse
from pathlib import Path

from azure_rest import AzureError, get_token, request

SAMPLES = Path(__file__).resolve().parent.parent / "samples" / "docs"
AUDIENCES = ("all-employees", "it-staff")
STORAGE_VERSION = "2025-01-05"


def upload(account: str, container: str, path: Path, token: str) -> bool:
    """Uploads one file unless the blob already has the same content. Returns whether it did."""
    data = path.read_bytes()
    md5 = base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()
    url = f"https://{account}.blob.core.windows.net/{container}/{urllib.parse.quote(path.name)}"
    headers = {"x-ms-version": STORAGE_VERSION}
    # A new role assignment can take several minutes to reach storage.
    try:
        _, response, _ = request(
            "HEAD", url, token, headers=headers, retry_statuses=(403,), attempts=20, delay=30
        )
        if {key.lower(): value for key, value in response.items()}.get("content-md5") == md5:
            return False
    except AzureError as error:
        if error.status != 404:
            raise
    headers |= {
        "x-ms-blob-type": "BlockBlob",
        "x-ms-blob-content-md5": md5,
        "Content-Type": "text/markdown; charset=utf-8",
    }
    request("PUT", url, token, data=data, headers=headers, retry_statuses=(403,), attempts=20)
    return True


def load(storage_id: str, containers: dict[str, str], audiences: list[str]) -> None:
    account = storage_id.rstrip("/").rsplit("/", 1)[-1]
    token = get_token("https://storage.azure.com")
    for audience in audiences:
        files = sorted((SAMPLES / audience).glob("*.md"))
        uploaded = sum(upload(account, containers[audience], path, token) for path in files)
        print(f"{audience}: {uploaded} of {len(files)} sample documents uploaded.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--outputs", help="JSON outputs of the main.bicep deployment")
    source.add_argument("--storage-account-id", help="resource ID of the storage account")
    parser.add_argument(
        "--all-container",
        default=os.environ.get("DOCS_CONTAINER_ALL", "policies-and-operational-procedures"),
    )
    parser.add_argument(
        "--it-container", default=os.environ.get("DOCS_CONTAINER_IT", "it-staff-documents")
    )
    parser.add_argument("--only", choices=AUDIENCES, help="upload only one audience's documents")
    args = parser.parse_args(argv)
    storage_id = args.storage_account_id
    if args.outputs:
        with open(args.outputs, encoding="utf-8") as file:
            storage_id = json.load(file)["documentStorageAccountId"]["value"]
    containers = {"all-employees": args.all_container, "it-staff": args.it_container}
    try:
        load(storage_id, containers, [args.only] if args.only else list(AUDIENCES))
    except AzureError as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
