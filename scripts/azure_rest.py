"""Minimal Azure REST calls for the deployment scripts, using the signed-in Azure CLI identity."""

import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request

_GUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_RESOURCE_ID = re.compile(r"/subscriptions/[^\s'\",;]+", re.IGNORECASE)
_BLOB_URL = re.compile(r"https://[a-z0-9]+\.(blob|dfs)\.core\.windows\.net[^\s'\",;]*", re.I)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")


class AzureError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def redact(text: str) -> str:
    """Removes identifiers and tokens, because workflow logs of a public repository are public."""
    text = _BLOB_URL.sub("<blob-url>", _RESOURCE_ID.sub("<resource-id>", text))
    return _GUID.sub("<guid>", _JWT.sub("<token>", text))


def az(*args: str) -> str:
    executable = shutil.which("az")
    if not executable:
        raise AzureError("The Azure CLI (az) isn't installed.")
    result = subprocess.run(  # noqa: S603
        [executable, *args, "--only-show-errors"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise AzureError(f"az {' '.join(args[:3])} failed: {redact(result.stderr.strip())}")
    return result.stdout.strip()


def get_token(resource: str) -> str:
    return az(
        "account", "get-access-token", "--resource", resource, "--query", "accessToken", "-o", "tsv"
    )


def _error_message(body: bytes) -> str:
    text = body.decode("utf-8", "replace")
    try:
        error = json.loads(text)["error"]
        text = f"{error.get('code', '')}: {error.get('message', '')}"
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return redact(text[:1000])


def request(
    method: str,
    url: str,
    token: str,
    *,
    body: object = None,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    retry_statuses: tuple[int, ...] = (),
    attempts: int = 6,
    delay: float = 10,
) -> tuple[int, dict[str, str], bytes]:
    """Sends one request, retrying throttling and server errors plus any statuses given."""
    if not url.startswith("https://"):
        raise AzureError("Only HTTPS URLs are allowed.")
    if body is not None:
        data = json.dumps(body).encode()
    all_headers = {"Authorization": f"Bearer {token}", **(headers or {})}
    if body is not None:
        all_headers.setdefault("Content-Type", "application/json")
    retryable = {429, 500, 502, 503, 504, *retry_statuses}
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=data, method=method, headers=all_headers)  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=120) as response:  # noqa: S310
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            content = error.read()
            if error.code in retryable and attempt < attempts:
                time.sleep(delay)
                continue
            raise AzureError(
                f"{method} failed with HTTP {error.code}: {_error_message(content)}", error.code
            ) from None
        except urllib.error.URLError as error:
            if attempt < attempts:
                time.sleep(delay)
                continue
            raise AzureError(f"{method} failed: {redact(str(error.reason))}") from None
    raise AssertionError("unreachable")


def json_request(method: str, url: str, token: str, **kwargs) -> dict:
    _, _, content = request(method, url, token, **kwargs)
    return json.loads(content) if content else {}
