"""The ticket tools Agent Service calls, in front of the Zammad MCP server.

The MCP server runs every call as the signed-in user, but Zammad's own permissions also show
agents their groups' tickets and customers their organization's tickets. So this guard returns only
tickets whose customer is the signed-in user, and creates only tickets the user confirmed.
"""

import json
import logging
from html.parser import HTMLParser

from mcp import types
from mcp.server.lowlevel import Server
from opentelemetry.trace import SpanKind, Status, StatusCode

from app import tracing
from app.confirmations import PRIORITIES, InvalidTicketError, normalize_ticket
from app.ticket_identity import ASSERTION_HEADER, IdentityError, read_assertion
from app.zammad_upstream import UpstreamError

log = logging.getLogger(__name__)

PAGE_SIZE = 100
MAX_PAGES = 20
MAX_LISTED = 50
MAX_BODY = 4000
NOT_FOUND = "Ticket not found."

TOOLS = [
    types.Tool(
        name="zammad_list_tickets",
        description="List the signed-in user's own support tickets, newest first.",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    types.Tool(
        name="zammad_get_ticket",
        description="Get one of the signed-in user's own tickets, with its public replies.",
        input_schema={
            "type": "object",
            "properties": {"ticketId": {"type": "integer", "minimum": 1}},
            "required": ["ticketId"],
            "additionalProperties": False,
        },
    ),
    types.Tool(
        name="zammad_create_ticket",
        description="Create a support ticket for the signed-in user, after they confirm it.",
        input_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string", "minLength": 3, "maxLength": 200},
                "body": {"type": "string", "minLength": 3, "maxLength": 5000},
                "priorityId": {
                    "type": "integer",
                    "enum": list(PRIORITIES),
                    "description": "1 low, 2 normal, 3 high.",
                },
            },
            "required": ["title", "body", "priorityId"],
            "additionalProperties": False,
        },
    ),
]

# What the guard needs from the MCP server: tool name and the parameters it sends.
REQUIRED_UPSTREAM = {
    "zammad_whoami": set(),
    "zammad_list_tickets": {"page", "perPage"},
    "zammad_get_ticket": {"ticketId", "includeArticles"},
    "zammad_create_ticket": {"title", "body", "priorityId"},
}


class GuardError(Exception):
    """A refusal whose message is safe to show the user."""


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("br", "p", "div", "li"):
            self.parts.append("\n")


def _plain_body(article: dict) -> str:
    body = str(article.get("body") or "")
    if "html" in str(article.get("content_type")):
        parser = _Text()
        parser.feed(body)
        parser.close()
        body = "".join(parser.parts)
    return body.strip()[:MAX_BODY]


def _summary(ticket: dict) -> dict:
    fields = ("id", "number", "title", "state", "priority", "created_at", "updated_at")
    return {field: ticket.get(field) for field in fields}


class TicketGuard:
    def __init__(self, upstream, confirmations):
        self._upstream = upstream
        self._confirmations = confirmations

    async def call(self, user: str, tool: str, args: dict) -> object:
        """Runs a ticket tool as `user`, who the caller has already authenticated."""
        if tool not in {t.name for t in TOOLS}:
            raise GuardError("Unknown ticket tool.")
        ticket = normalize_ticket(args) if tool == "zammad_create_ticket" else None
        async with self._upstream.session(user) as session:
            me = await self._me(session, user)
            if tool == "zammad_list_tickets":
                return await self._list(session, me)
            if tool == "zammad_get_ticket":
                return await self._get(session, me, args.get("ticketId"))
            return await self._create(session, me, user, ticket)

    async def _me(self, session, user: str) -> int:
        try:
            me = await session.call("zammad_whoami", {})
        except UpstreamError as error:
            raise GuardError("Your account wasn't found in the ticket system.") from error
        names = {str(me.get(key) or "").lower() for key in ("login", "email")}
        if user not in names or not isinstance(me.get("id"), int):
            raise GuardError("Your account wasn't found in the ticket system.")
        return me["id"]

    async def _list(self, session, me: int) -> dict:
        mine, complete = [], False
        for page in range(1, MAX_PAGES + 1):
            tickets = await session.call(
                "zammad_list_tickets", {"page": page, "perPage": PAGE_SIZE}
            )
            if not isinstance(tickets, list):
                raise GuardError("The ticket system returned an unexpected result.")
            mine += [_summary(t) for t in tickets if t.get("customer_id") == me]
            if len(tickets) < PAGE_SIZE:
                complete = True
                break
        mine.reverse()  # The server lists the oldest first.
        return {"tickets": mine[:MAX_LISTED], "total": len(mine), "complete": complete}

    async def _get(self, session, me: int, ticket_id: object) -> dict:
        if not isinstance(ticket_id, int) or isinstance(ticket_id, bool) or ticket_id < 1:
            raise GuardError(NOT_FOUND)
        try:
            data = await session.call(
                "zammad_get_ticket", {"ticketId": ticket_id, "includeArticles": True}
            )
        except UpstreamError as error:
            # The same answer for missing and forbidden tickets, so ids reveal nothing.
            raise GuardError(NOT_FOUND) from error
        ticket = data.get("ticket") if isinstance(data, dict) else None
        if not isinstance(ticket, dict) or ticket.get("customer_id") != me:
            raise GuardError(NOT_FOUND)
        replies = [
            {
                "from": article.get("sender"),
                "created_at": article.get("created_at"),
                "text": _plain_body(article),
            }
            for article in data.get("articles") or []
            if article.get("internal") is False
        ]
        return {**_summary(ticket), "messages": replies}

    async def _create(self, session, me: int, user: str, ticket: dict) -> dict:
        if not await self._confirmations.consume(user, ticket):
            raise GuardError("The user hasn't confirmed this exact ticket. Nothing was created.")
        unconfirmed = (
            "The ticket system didn't confirm the new ticket. Check your tickets before trying "
            "again."
        )
        try:
            created = await session.call("zammad_create_ticket", ticket)
        except Exception as error:
            raise GuardError(unconfirmed) from error
        if not isinstance(created, dict) or created.get("customer_id") != me:
            raise GuardError(unconfirmed)
        return {key: created.get(key) for key in ("id", "number", "title")}


def _result(text: str, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)], is_error=is_error
    )


def mcp_server(guard: TicketGuard, assertion_key: str) -> Server:
    async def list_tools(context, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=TOOLS)

    async def call_tool(context, params) -> types.CallToolResult:
        tool = params.name if params.name in {t.name for t in TOOLS} else "unknown"
        with tracing.span(f"ticket {tool}", {"gen_ai.tool.name": tool}, SpanKind.SERVER) as current:
            try:
                token = context.request.headers.get(ASSERTION_HEADER)
                user, conversation_id = read_assertion(assertion_key, token)
                current.set_attribute("conversation.id", conversation_id)
                data = await guard.call(user, params.name, params.arguments or {})
            except (IdentityError, GuardError, InvalidTicketError) as error:
                log.info("ticket tool %s refused: %s", params.name, type(error).__name__)
                current.set_attributes(
                    {"tool.outcome": "refused", "error.type": type(error).__name__}
                )
                return _result(str(error), is_error=True)
            except Exception as error:
                # Only the type: messages and tracebacks can carry ticket content.
                log.warning("ticket tool %s failed: %s", params.name, type(error).__name__)
                current.set_attributes(
                    {"tool.outcome": "failed", "error.type": type(error).__name__}
                )
                current.set_status(Status(StatusCode.ERROR))
                return _result("The ticket system is unavailable right now.", is_error=True)
            current.set_attribute("tool.outcome", "ok")
            if tool == "zammad_create_ticket":
                current.set_attribute("ticket.number", str(data.get("number")))
            return _result(json.dumps(data))

    return Server("ticket-guard", on_list_tools=list_tools, on_call_tool=call_tool)
