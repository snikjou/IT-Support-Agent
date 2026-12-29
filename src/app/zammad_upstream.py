"""Client for the hosted Zammad MCP server. Each session acts as one Zammad user (X-MCP-User)."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
from mcp import types
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

# X-MCP-User for calls that read no Zammad data, like listing tools.
NO_USER = "healthcheck@invalid.invalid"


class UpstreamError(RuntimeError):
    pass


class McpSession:
    def __init__(self, client: Client):
        self._client = client

    async def call(self, tool: str, args: dict) -> object:
        result = await self._client.call_tool(tool, args)
        text = "".join(c.text for c in result.content if isinstance(c, types.TextContent))
        if result.is_error:
            raise UpstreamError(f"{tool} failed.")
        try:
            return json.loads(text)
        except ValueError as error:
            raise UpstreamError(f"{tool} returned an unexpected result.") from error

    async def tool_schemas(self) -> dict[str, dict]:
        result = await self._client.list_tools()
        return {tool.name: tool.input_schema for tool in result.tools}


class McpUpstream:
    def __init__(self, url: str, token: str, timeout: float = 30):
        self._url = url
        self._token = token
        self._timeout = timeout

    @asynccontextmanager
    async def session(self, user: str) -> AsyncIterator[McpSession]:
        headers = {"Authorization": f"Bearer {self._token}", "X-MCP-User": user}
        try:
            async with httpx2.AsyncClient(headers=headers, timeout=self._timeout) as http:
                transport = streamable_http_client(self._url, http_client=http)
                async with Client(transport, mode="legacy") as client:
                    yield McpSession(client)
        except BaseExceptionGroup as group:
            # The client's task groups wrap errors, including ones raised by the caller's code.
            error: BaseException = group
            while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
                error = error.exceptions[0]
            raise error from None
