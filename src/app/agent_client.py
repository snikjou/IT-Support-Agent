"""Calls the agent with the web app's managed identity.

Only the agent's own endpoint serves the version that the deployment pinned. The project's
Responses API with an agent reference would serve the newest version instead.
"""

import asyncio

import httpx2

AGENT_NAME = "it-support"
AI_SCOPE = "https://ai.azure.com/.default"
TIMEOUT_SECONDS = 180


class AgentError(Exception):
    def __init__(self, status: int = 0, code: str = "", duplicate_approval: bool = False):
        super().__init__(f"Agent Service failed with HTTP {status} {code}".strip())
        self.status, self.code, self.duplicate_approval = status, code, duplicate_approval


class AgentClient:
    def __init__(self, project_endpoint: str, credential, http: httpx2.AsyncClient):
        self._base = f"{project_endpoint.rstrip('/')}/agents/{AGENT_NAME}/endpoint/protocols/openai"
        self._credential = credential
        self._http = http

    async def create_conversation(self) -> str:
        return str((await self._post("conversations", {}))["id"])

    async def respond(self, conversation_id: str, items: list, structured_inputs: dict) -> dict:
        body = {
            "conversation": conversation_id,
            "input": items,
            "structured_inputs": structured_inputs,
        }
        response = await self._post("responses", body)
        if response.get("status") != "completed":
            error = response.get("error") or response.get("incomplete_details") or {}
            raise AgentError(200, str(error.get("code") or error.get("reason") or ""))
        return response

    async def _post(self, path: str, body: dict) -> dict:
        token = await asyncio.to_thread(self._credential.get_token, AI_SCOPE)
        try:
            response = await self._http.post(
                f"{self._base}/{path}",
                params={"api-version": "v1"},
                json=body,
                headers={"Authorization": f"Bearer {token.token}"},
                timeout=TIMEOUT_SECONDS,
            )
            data = response.json()
        except (httpx2.HTTPError, ValueError) as error:
            raise AgentError() from error
        if response.status_code >= 400:
            error = data.get("error") if isinstance(data, dict) else None
            error = error if isinstance(error, dict) else {}
            # The message stays out of the exception: it can quote what the user typed.
            raise AgentError(
                response.status_code,
                str(error.get("code") or ""),
                "Duplicate MCP approval response" in str(error.get("message")),
            )
        return data
