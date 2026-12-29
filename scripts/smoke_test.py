"""Checks the deployed web app from outside, without printing its address.

It checks that the chat page is served, starts sign-in with Entra ID and refuses callers who aren't
signed in. With ticket tools, it also checks that the guard reaches the Zammad MCP server, refuses
callers without the connection token and refuses tool calls without a signed-in user.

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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def sign_in_redirect(url: str) -> str:
    """Where /auth/login sends the browser."""
    try:
        with urllib.request.build_opener(_NoRedirect).open(f"{url}/auth/login", timeout=60):
            return ""
    except urllib.error.HTTPError as error:
        return error.headers.get("Location", "") if error.code == 302 else ""


def check_chat(url: str) -> None:
    status, _ = fetch(f"{url}/")
    expect(status == 200, f"The chat page isn't served (HTTP {status}).")
    for path, body in (("/api/me", None), ("/api/conversations", {})):
        status, _ = fetch(f"{url}{path}", body=body)
        expect(status == 401, f"{path} must refuse callers who aren't signed in, got {status}.")
    expect(
        sign_in_redirect(url).startswith("https://login.microsoftonline.com/"),
        "Sign-in doesn't redirect to Entra ID.",
    )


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
    check_chat(url)
    print("The chat starts sign-in and refuses callers who aren't signed in.")
    if outputs["zammadMcpName"]:
        wait_for_ok(f"{url}/healthz/tickets", "The Zammad MCP server")
        check_guard(f"{url}/mcp-guard", os.environ["MCP_HTTP_TOKEN"])
        print("The ticket guard reaches the MCP server and refuses unidentified callers.")


if __name__ == "__main__":
    main()
