"""The chat API: conversations, answers with sources, and ticket confirmation cards.

The browser only ever names a conversation or a card that the server gave this user. A card carries
the one confirmation id for its ticket, so clicking Confirm twice creates one ticket.
"""

import asyncio
import json
import logging
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from opentelemetry.trace import SpanKind
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse

from app import tracing
from app.agent_client import AgentError
from app.confirmations import PRIORITIES, InvalidTicketError, normalize_ticket
from app.knowledge import MissingUserTokenError, structured_inputs
from app.sources import Documents
from app.ticket_identity import ASSERTION_INPUT, issue_assertion
from app.web_auth import SEARCH_SCOPE, Session, Sessions

CREATE_TOOL = ("ticket-creation", "zammad_create_ticket")
MAX_CONVERSATIONS = 50
# Private-use characters mark citations in the reply, so the page never parses links out of text.
CITE_OPEN, CITE_CLOSE = "\ue000", "\ue001"
MARKER = re.compile("\u3010[^\u3010\u3011]*\u3011")
SEARCHED_SHOWN = 3
UNFINISHED = "The request didn't finish. Check your tickets before trying again."
UNCLEAR = "The result isn't clear. Ask for your tickets to check."
PROCESSED = "This request was already processed. Ask for your tickets to check."

log = logging.getLogger(__name__)


@dataclass
class Card:
    approval_id: str
    ticket: dict
    other_approval_ids: list[str] = field(default_factory=list)
    id: str = field(default_factory=lambda: secrets.token_urlsafe(32))

    def public(self, requester: str) -> dict:
        priority = self.ticket["priorityId"]
        return {
            "id": self.id,
            "title": self.ticket["title"],
            "body": self.ticket["body"],
            "priorityId": priority,
            "priority": PRIORITIES[priority],
            "requester": requester,
        }


@dataclass
class Conversation:
    id: str
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    documents: set = field(default_factory=set)
    card: Card | None = None


class ConversationRef(BaseModel):
    conversationId: str = Field(max_length=200)


class NewMessage(ConversationRef):
    message: str = Field(min_length=1, max_length=4000)


class TicketFields(BaseModel):
    title: str = Field(max_length=200)
    body: str = Field(max_length=5000)
    priorityId: int


class CardDecision(ConversationRef):
    ticket: TicketFields | None = None


def _message(text: str) -> dict:
    return {"type": "message", "role": "user", "content": text}


def _decision(approval_id: str, approve: bool) -> dict:
    return {"type": "mcp_approval_response", "approval_request_id": approval_id, "approve": approve}


def _approvals(response: dict) -> list[dict]:
    return [i for i in response.get("output", []) if i.get("type") == "mcp_approval_request"]


def _ticket(approval: dict) -> dict | None:
    if (approval.get("server_label"), approval.get("name")) != CREATE_TOOL:
        return None
    try:
        return normalize_ticket(json.loads(approval.get("arguments") or ""))
    except (InvalidTicketError, ValueError):
        return None


def _plain(text: str) -> str:
    return MARKER.sub("", text).replace(CITE_OPEN, "").replace(CITE_CLOSE, "")


def cite(text: str, annotations: list, locate, documents: set, sources: list) -> str:
    """Replaces the model's citation markers with numbers of retrieved documents.

    `sources` collects the cited documents. Citations of anything else are dropped.
    """

    def number(url: object) -> str:
        location = locate(url)
        if location not in documents:
            return ""
        if location not in sources:
            sources.append(location)
        return f"{CITE_OPEN}{sources.index(location) + 1}{CITE_CLOSE}"

    pieces, position = [], 0
    citations = [a for a in annotations if a.get("type") == "url_citation"]
    for annotation in sorted(citations, key=lambda a: a.get("start_index") or 0):
        start, end = annotation.get("start_index"), annotation.get("end_index")
        ref = number(annotation.get("url"))
        if (
            isinstance(start, int)
            and isinstance(end, int)
            and position <= start < end
            and MARKER.fullmatch(text[start:end])
        ):
            pieces += [_plain(text[position:start]), ref]
            position = end
    pieces.append(_plain(text[position:]))
    return "".join(pieces)


def creation_result(response: dict) -> str:
    """What the ticket tool reported, so the user doesn't depend on the model's wording."""
    for item in response.get("output", []):
        if item.get("type") == "mcp_call" and item.get("server_label") == CREATE_TOOL[0]:
            output = item.get("output") or ""
            try:
                ticket = json.loads(output)
            except ValueError:
                ticket = None
            if isinstance(ticket, dict) and ticket.get("number"):
                return f"Ticket #{ticket['number']} was created."
            return str(output or item.get("error") or "")[:500] or UNCLEAR
    return UNCLEAR


class Chat:
    def __init__(self, agent, documents: Documents, confirmations=None, assertion_key: str = ""):
        """Without an assertion key, the agent has no ticket tools."""
        self.agent, self.documents = agent, documents
        self._confirmations, self._assertion_key = confirmations, assertion_key

    @property
    def ticketing(self) -> bool:
        return bool(self._assertion_key)

    async def inputs(self, session: Session, conversation_id: str = "") -> dict:
        """The signed-in user's identity for one agent call. Refuses without their Search token."""
        try:
            inputs = structured_inputs(await session.tokens.get(SEARCH_SCOPE))
        except MissingUserTokenError as error:
            raise HTTPException(401, "Sign in again.") from error
        if self.ticketing:
            inputs[ASSERTION_INPUT] = issue_assertion(
                self._assertion_key, session.upn, conversation_id
            )
        return inputs

    async def _respond(self, conversation: Conversation, items: list, inputs: dict) -> dict:
        decisions = [i["approve"] for i in items if i["type"] == "mcp_approval_response"]
        attributes = {
            "conversation.id": conversation.id,
            "approvals.approved": decisions.count(True),
            "approvals.rejected": decisions.count(False),
        }
        with tracing.span("agent.respond", attributes, SpanKind.CLIENT) as current:
            response = await self.agent.respond(conversation.id, items, inputs)
            tracing.record_response(current, response, conversation.id, self.documents)
        conversation.card = None  # Only a completed call settles the pending approval.
        return response

    async def _reject(self, conversation: Conversation, approval_ids: list, inputs: dict) -> dict:
        """Rejects approvals, including new ones the model asks for right away."""
        output = []
        for _ in range(3):
            items = [_decision(i, False) for i in approval_ids]
            response = await self._respond(conversation, items, inputs)
            output += response.get("output", [])
            approval_ids = [a["id"] for a in _approvals(response)]
            if not approval_ids:
                break
        return {"output": output}

    async def send(self, session: Session, conversation: Conversation, text: str) -> dict:
        inputs = await self.inputs(session, conversation.id)
        response = await self._respond(conversation, [_message(text)], inputs)
        return await self._answer(session, conversation, response, inputs)

    async def confirm(self, session: Session, conversation: Conversation, card: Card) -> dict:
        inputs = await self.inputs(session, conversation.id)
        # False only means an earlier try for this card recorded it; the guard uses it once.
        await self._confirmations.confirm(session.upn, card.id, card.ticket)
        items = [_decision(card.approval_id, True)]
        items += [_decision(i, False) for i in card.other_approval_ids]
        try:
            response = await self._respond(conversation, items, inputs)
        except AgentError as error:
            if error.duplicate_approval:
                return self._settled(conversation, PROCESSED)
            log.warning("confirmation failed: %s", error)
            raise HTTPException(502, UNFINISHED) from error
        return await self._answer(
            session, conversation, response, inputs, creation_result(response)
        )

    async def cancel(self, session: Session, conversation: Conversation, card: Card) -> dict:
        inputs = await self.inputs(session, conversation.id)
        try:
            ids = [card.approval_id, *card.other_approval_ids]
            response = await self._reject(conversation, ids, inputs)
        except AgentError as error:
            if error.duplicate_approval:
                return self._settled(conversation, PROCESSED)
            raise
        # Agent Service refuses a second answer, so a rejection means the tool never ran.
        return await self._answer(
            session, conversation, response, inputs, "Cancelled. No ticket was created."
        )

    async def edit(
        self, session: Session, conversation: Conversation, card: Card, ticket: dict
    ) -> dict:
        """Rejects the proposal and asks for the edited ticket, which needs a new confirmation."""
        inputs = await self.inputs(session, conversation.id)
        try:
            ids = [card.approval_id, *card.other_approval_ids]
            await self._reject(conversation, ids, inputs)
        except AgentError as error:
            if error.duplicate_approval:
                return self._settled(conversation, PROCESSED)
            raise
        request = (
            "I edited the ticket. Create a support ticket with exactly these values, unchanged:\n"
            f"title: {json.dumps(ticket['title'])}\n"
            f"description: {json.dumps(ticket['body'])}\n"
            f"priorityId: {ticket['priorityId']}"
        )
        try:
            reply = await self.send(session, conversation, request)
        except AgentError as error:
            # The old proposal is already rejected, so the page must drop its card.
            log.warning("proposing the edited ticket failed: %s", error)
            return self._settled(
                conversation, "Your edit didn't go through, so nothing was created. Ask again."
            )
        if conversation.card and conversation.card.ticket != ticket:
            reply["notice"] = "Check the values: the assistant changed some of what you typed."
        return reply

    async def _answer(
        self,
        session: Session,
        conversation: Conversation,
        response: dict,
        inputs: dict,
        notice: str = "",
    ) -> dict:
        approvals = _approvals(response)
        card = next((Card(a["id"], t) for a in approvals if (t := _ticket(a))), None)
        if card:
            card.other_approval_ids = [a["id"] for a in approvals if a["id"] != card.approval_id]
            conversation.card = card
        elif approvals:
            rejected = await self._reject(conversation, [a["id"] for a in approvals], inputs)
            response = {"output": response.get("output", []) + rejected["output"]}
            notice = "The assistant proposed an invalid ticket, so nothing was created."

        searched, sources, texts = [], [], []
        for item in response.get("output", []):
            if item.get("type") == "mcp_call" and item.get("server_label") == "knowledge-base":
                found = self.documents.retrieved(item.get("output") or "")
                conversation.documents.update(found)
                searched += found
            elif item.get("type") == "message":
                for part in item.get("content") or []:
                    if part.get("type") == "output_text":
                        annotations = part.get("annotations") or []
                        texts.append(
                            cite(part.get("text", ""), annotations, self.documents.locate,
                                 conversation.documents, sources)
                        )  # fmt: skip
        # Without citations, the documents the answer was searched in are still one click away.
        searched = [] if sources else list(dict.fromkeys(searched))[:SEARCHED_SHOWN]
        return {
            "reply": "\n\n".join(t.strip() for t in texts if t.strip()),
            "sources": [self.documents.link(location) for location in sources],
            "searched": [self.documents.link(location) for location in searched],
            "card": conversation.card.public(session.upn) if conversation.card else None,
            "notice": notice,
        }

    def _settled(self, conversation: Conversation, notice: str) -> dict:
        conversation.card = None
        return {"reply": "", "sources": [], "searched": [], "card": None, "notice": notice}


def _turn(conversation: Conversation, action: str):
    """The span of one request from the page, which the agent call and its steps belong to."""
    attributes = {"conversation.id": conversation.id, "chat.action": action}
    return tracing.span(f"chat {action}", attributes, SpanKind.SERVER)


@asynccontextmanager
async def _exclusive(conversation: Conversation):
    """One request at a time per conversation: a second one is refused, not queued."""
    if conversation.lock.locked():
        raise HTTPException(409, "Still working on your last request.")
    async with conversation.lock:
        yield


async def agent_failure(request: Request, error: AgentError) -> JSONResponse:
    log.warning("agent call failed: %s", error)
    if error.code == "content_filter":
        status, detail = 400, "The content filter blocked this request."
    elif error.status == 429:
        status, detail = 429, "The assistant is busy. Try again in a minute."
    else:
        status, detail = 502, "The assistant is unavailable right now. Try again."
    return JSONResponse({"detail": detail}, status_code=status)


def chat_router(chat: Chat, sessions: Sessions) -> APIRouter:
    router = APIRouter(prefix="/api")
    signed_in = Annotated[Session, Depends(sessions.require)]
    changing = Annotated[Session, Depends(sessions.require_csrf)]

    def owned(session: Session, conversation_id: str) -> Conversation:
        conversation = session.conversations.get(conversation_id)
        if conversation is None:
            raise HTTPException(404, "Conversation not found. Start a new one.")
        return conversation

    @router.get("/me")
    async def me(session: signed_in):
        return {
            "name": session.name,
            "upn": session.upn,
            "csrfToken": session.csrf,
            "ticketing": chat.ticketing,
        }

    @router.post("/conversations")
    async def new_conversation(session: changing):
        await chat.inputs(session)  # Refuses before anything is created.
        conversation = Conversation(await chat.agent.create_conversation())
        session.conversations[conversation.id] = conversation
        while len(session.conversations) > MAX_CONVERSATIONS:
            del session.conversations[next(iter(session.conversations))]
        return {"conversationId": conversation.id}

    @router.post("/chat")
    async def send(message: NewMessage, session: changing):
        conversation = owned(session, message.conversationId)
        with _turn(conversation, "send"):
            async with _exclusive(conversation):
                if conversation.card:
                    raise HTTPException(409, "Confirm, edit or cancel the ticket first.")
                return await chat.send(session, conversation, message.message)

    @router.post("/cards/{card_id}/{action}")
    async def decide(
        card_id: str,
        action: Literal["confirm", "cancel", "edit"],
        decision: CardDecision,
        session: changing,
    ):
        conversation = owned(session, decision.conversationId)
        with _turn(conversation, action):
            async with _exclusive(conversation):
                card = conversation.card
                if card is None or card.id != card_id:
                    raise HTTPException(409, "This ticket card is no longer active.")
                if action == "confirm":
                    return await chat.confirm(session, conversation, card)
                if action == "cancel":
                    return await chat.cancel(session, conversation, card)
                if decision.ticket is None:
                    raise HTTPException(422, "Send the edited ticket.")
                try:
                    ticket = normalize_ticket(decision.ticket.model_dump())
                except InvalidTicketError as error:
                    raise HTTPException(422, str(error)) from error
                return await chat.edit(session, conversation, card, ticket)

    return router
