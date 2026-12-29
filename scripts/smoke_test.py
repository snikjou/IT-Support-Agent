"""Checks the deployed web app from outside, without printing its address.

With ticket tools, it also checks that the guard reaches the Zammad MCP server, refuses callers
without the connection token and refuses tool calls without a signed-in user.

Usage: MCP_HTTP_TOKEN=... python3 scripts/smoke_test.py --outputs outputs.json
"""

import argparse
import json
import os
import time
import urllib.error
import urllib.request

ATTEMPTS = 20
DELAY = 15


def fetch(url: str, *, body: dict | None = None, token: str = "") -> tuple[int, bytes]:
    headers = {"Accept": "application/json, text/event-stream"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def wait_for_ok(url: str, what: str) -> None:
    """A new revision needs a moment, and an app scaled to zero starts on the first request."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            status, content = fetch(url)
        except urllib.error.URLError as error:
            status, content = 0, str(error.reason).encode()
        if status == 200:
            return
        if attempt < ATTEMPTS:
            time.sleep(DELAY)
    detail = content[:200].decode("utf-8", "replace")
    raise SystemExit(f"{what} isn't healthy (HTTP {status}): {detail}")


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def check_guard(url: str, token: str) -> None:
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "zammad_list_tickets", "arguments": {}},
    }
    status, _ = fetch(url, body=call)
    expect(status == 401, f"The guard must refuse callers without its token, got HTTP {status}.")
    status, content = fetch(url, body=call, token=token)
    expect(status == 200, f"The guard refused its own token with HTTP {status}.")
    result = json.loads(content).get("result") or {}
    text = " ".join(part.get("text", "") for part in result.get("content", []))
    expect(
        result.get("isError") is True and text == "Tickets need a signed-in user.",
        "The guard must refuse tool calls without a signed-in user.",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", required=True, help="outputs of infra/main.bicep, as JSON")
    with open(parser.parse_args().outputs, encoding="utf-8") as file:
        outputs = {name: item["value"] for name, item in json.load(file).items()}
    url = outputs["webAppUrl"]
    wait_for_ok(f"{url}/healthz", "The web app")
    print("The web app is healthy.")
    if outputs["zammadMcpName"]:
        wait_for_ok(f"{url}/healthz/tickets", "The Zammad MCP server")
        check_guard(f"{url}/mcp-guard", os.environ["MCP_HTTP_TOKEN"])
        print("The ticket guard reaches the MCP server and refuses unidentified callers.")


if __name__ == "__main__":
    main()
