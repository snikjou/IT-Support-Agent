"""Signs a test user in with a password and authenticator code, and returns a user access token.

The user completes the Azure CLI's device code sign-in in a headless browser, with a separate
Azure CLI profile that's deleted afterwards. Nothing secret is printed.
"""

import base64
import hashlib
import hmac
import os
import re
import shutil
import subprocess
import tempfile
import time

DEVICE_LOGIN = "https://microsoft.com/devicelogin"
_DEVICE_CODE = re.compile(r"enter the code\s+([A-Z0-9]{8,12})")


def totp(secret: str, at: float | None = None) -> str:
    """RFC 6238 code, as an authenticator app shows it."""
    secret = secret.replace(" ", "").upper()
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    counter = int((time.time() if at is None else at) // 30)
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{value % 1_000_000:06d}"


def _complete_in_browser(code: str, username: str, password: str, secret: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        step = "the device code"
        try:
            page = browser.new_page()
            page.set_default_timeout(60_000)
            page.goto(DEVICE_LOGIN)
            page.fill("input[name=otc]", code)
            page.click("input[type=submit]")
            step = "the username"
            page.fill("input[name=loginfmt]", username)
            page.click("input[type=submit]")
            step = "the password"
            page.fill("input[name=passwd]", password)
            page.click("input[type=submit]")
            step = "the authenticator code"
            otp = page.locator("input[name=otc]")
            otp.wait_for()
            otp.fill(totp(secret))
            page.click("input[type=submit]")
            step = "the confirmation"
            # Skips the optional passkey prompt, then approves the device sign-in that this
            # process started.
            done = page.get_by_text("You have signed in")
            prompts = [
                page.get_by_role("link", name="Not now", exact=True),
                page.locator("#idBtn_Approve"),
                *(
                    page.get_by_role("button", name=name, exact=True)
                    for name in ("Not now", "Continue", "Yes", "No")
                ),
            ]
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and not done.count():
                for button in prompts:
                    if button.count() and button.first.is_visible():
                        button.first.click()
                        break
                page.wait_for_timeout(1000)
            if not done.count():
                raise TimeoutError
        except Exception as error:
            # Playwright's messages can quote the typed values, so they're dropped.
            raise RuntimeError(
                f"The test user's sign-in failed at {step} ({type(error).__name__})."
            ) from None
        finally:
            browser.close()


def _kill(process: subprocess.Popen) -> None:
    # On Windows, az is a batch file, so its Python child needs killing too.
    if os.name == "nt":
        taskkill = os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe")
        subprocess.run([taskkill, "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        process.kill()


def access_token(resource: str, username: str, password: str, secret: str) -> str:
    az = shutil.which("az")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        env = os.environ | {
            "AZURE_CONFIG_DIR": profile,
            "AZURE_CORE_LOGIN_EXPERIENCE_V2": "off",
            "AZURE_CORE_ENABLE_BROKER_ON_WINDOWS": "false",
        }
        login = subprocess.Popen(
            [az, "login", "--use-device-code", "--allow-no-subscriptions", "--output", "none"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            code = next(
                (m[1] for line in login.stderr if (m := _DEVICE_CODE.search(line))),
                None,
            )
            if not code:
                raise RuntimeError("The Azure CLI didn't show a device code.")
            _complete_in_browser(code, username, password, secret)
            login.communicate(timeout=180)
            if login.returncode != 0:
                raise RuntimeError("The test user's sign-in failed.")
        finally:
            if login.poll() is None:
                _kill(login)
        command = [az, "account", "get-access-token", "--resource", resource]
        result = subprocess.run(
            [*command, "--query", "accessToken", "--output", "tsv"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError("The Azure CLI didn't return a token for the test user.")
        return result.stdout.strip()
