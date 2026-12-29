"""The web chat over HTTP, with sign-in, Agent Service and Storage replaced by fakes.

The fake Agent Service follows the real approval flow and runs the real ticket guard when a
creation is approved, so these tests show what reaches Zammad.
"""

import asyncio
import base64
import json
import time
from types import SimpleNamespace

import httpx2
import pytest
from fastapi.testclient import TestClient
from test_ticket_guard import ALICE, BOB, ENV, KEY, TICKET, FakeZammad

from app import tracing
from app.agent_client import AgentError
from app.chat import CITE_CLOSE, CITE_OPEN, cite
from app.confirmations import MemoryConfirmations
from app.knowledge import TOKEN_INPUT
from app.main import create_app
from app.sources import Documents
from app.ticket_guard import GuardError, TicketGuard
from app.ticket_identity import ASSERTION_INPUT, verify_assertion
from app.web import ChatServices
from app.web_auth import SEARCH_SCOPE, STORAGE_SCOPE, EntraSignIn, SignInError, UserTokens

PUBLIC_URL = "https://chat.contoso.test"
TENANT = "00000000-0000-0000-0000-00000000000a"
CLIENT = "00000000-0000-0000-0000-00000000000b"
BLOB_URL = "https://docs.blob.core.windows.net"
HANDBOOK = f"{BLOB_URL}/policies/Employee%20handbook.md"
MARKER = "\u30105:1\u2020source\u3011"
DOCUMENTS = Documents(BLOB_URL, ["policies", "it-docs"])


def search_token(expires_in=3600, aud="https://search.azure.com"):
    claims = {"aud": aud, "scp": "user_impersonation", "exp": time.time() + expires_in}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"e30.{payload}.signature"


class FakeSignIn(EntraSignIn):
    def __init__(self):
        super().__init__(TENANT, CLIENT, lambda: "assertion")
        self.tokens = {}

    async def begin(self, redirect_uri):
        return {"auth_uri": f"https://login.contoso.test/?to={redirect_uri}", "state": "s1"}

    async def complete(self, flow, params):
        if params.get("state") != flow["state"]:
            raise SignInError("Sign-in failed.")
        user = params["code"]
        claims = {
            "aud": CLIENT,
            "tid": TENANT,
            "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
            "oid": user,
            "upn": user,
            "name": user.split("@")[0],
            "exp": time.time() + 3600,
        }
        stored = self.tokens.setdefault(user, {})
        stored.setdefault(SEARCH_SCOPE, search_token())
        stored.setdefault(STORAGE_SCOPE, f"storage-{user}")

        async def get(scope):
            return stored[scope]

        return claims, SimpleNamespace(get=get)


def _text(text, annotations=()):
    part = {"type": "output_text", "text": text, "annotations": list(annotations)}
    return {"type": "message", "content": [part]}


def _knowledge_answer():
    text = f"Passwords need 14 characters{MARKER}. Ask IT.\u30109:9\u2020source\u3011"
    start = text.index(MARKER)
    citation = {
        "type": "url_citation",
        "url": HANDBOOK,
        "start_index": start,
        "end_index": start + len(MARKER),
    }
    found = {"documents": [{"url": f"{BLOB_URL}/policies/Employee handbook.md"}]}
    return [
        {
            "type": "mcp_call",
            "server_label": "knowledge-base",
            "name": "knowledge_base_retrieve",
            "output": json.dumps(found),
        },
        _text(text, [citation]),
    ]


class FakeAgent:
    """Agent Service's approval flow, with the model's proposals."""

    def __init__(self, guard):
        self.guard = guard
        self.proposal = TICKET
        self.pending, self.answered, self.calls = {}, set(), []
        self.count = 0
        self.gate = None

    async def create_conversation(self):
        self.count += 1
        return f"conv_{self.count}"

    async def respond(self, conversation_id, items, inputs):
        self.calls.append((items, inputs))
        if self.gate:
            await self.gate.wait()
        output = []
        for item in items:
            if item["type"] == "message":
                assert not self.pending, "Agent Service refuses messages while approval pends"
                output += self._propose(item["content"])
            else:
                output += await self._decide(item, inputs)
        return {
            "status": "completed",
            "id": f"resp_{len(self.calls)}",
            "agent_reference": {"type": "agent_reference", "name": "it-support", "version": "7"},
            "usage": {"input_tokens": 100, "output_tokens": 20},
            "output": output,
        }

    def _propose(self, text):
        if text.startswith("I edited"):
            values = dict(line.split(": ", 1) for line in text.splitlines()[1:])
            ticket = {
                "title": json.loads(values["title"]),
                "body": json.loads(values["description"]),
                "priorityId": int(values["priorityId"]),
            }
        elif "ticket" in text:
            ticket = self.proposal
        else:
            return _knowledge_answer()
        self.count += 1
        approval_id = f"mcpr_{self.count}"
        self.pending[approval_id] = ticket
        return [
            {
                "type": "mcp_approval_request",
                "id": approval_id,
                "server_label": "ticket-creation",
                "name": "zammad_create_ticket",
                "arguments": json.dumps(ticket),
            }
        ]

    async def _decide(self, item, inputs):
        approval_id = item["approval_request_id"]
        if approval_id in self.answered:
            raise AgentError(400, duplicate_approval=True)
        self.answered.add(approval_id)
        ticket = self.pending.pop(approval_id)
        if not item["approve"]:
            return [_text("I didn't create it.")]
        user = verify_assertion(KEY, inputs[ASSERTION_INPUT])
        try:
            result = json.dumps(await self.guard.call(user, "zammad_create_ticket", ticket))
        except GuardError as error:
            result = str(error)
        return [
            {
                "type": "mcp_call",
                "server_label": "ticket-creation",
                "name": "zammad_create_ticket",
                "output": result,
            }
        ]


def storage(request):
    user = request.headers["authorization"].removeprefix("Bearer storage-")
    if request.url.path.startswith("/it-docs/") and user != BOB:
        return httpx2.Response(403)
    return httpx2.Response(200, content=b"# Handbook")


@pytest.fixture
def world():
    zammad, confirmations = FakeZammad(), MemoryConfirmations()
    agent = FakeAgent(TicketGuard(zammad, confirmations))
    services = ChatServices(
        sign_in=FakeSignIn(),
        agent=agent,
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(storage)),
        documents=DOCUMENTS,
        public_url=PUBLIC_URL,
    )
    app = create_app(ENV, upstream=zammad, confirmations=confirmations, chat=services)
    return SimpleNamespace(
        app=app, zammad=zammad, agent=agent, sign_in=services.sign_in, services=services
    )


def signed_in(app, user=ALICE):
    client = TestClient(app, base_url=PUBLIC_URL)
    assert client.get("/auth/login", follow_redirects=False).status_code == 302
    done = client.get(f"/auth/callback?state=s1&code={user}", follow_redirects=False)
    assert done.status_code == 303
    csrf = client.get("/api/me").json()["csrfToken"]
    client.headers.update({"X-CSRF-Token": csrf, "Origin": PUBLIC_URL})
    return client


def start(client):
    return client.post("/api/conversations").json()["conversationId"]


def say(client, conversation, message):
    return client.post("/api/chat", json={"conversationId": conversation, "message": message})


def decide(client, conversation, card, action, **extra):
    body = {"conversationId": conversation, **extra}
    return client.post(f"/api/cards/{card['id']}/{action}", json=body)


def proposed(world, user=ALICE):
    client = signed_in(world.app, user)
    conversation = start(client)
    reply = say(client, conversation, "Please open a ticket.").json()
    return client, conversation, reply["card"]


def test_nothing_works_without_a_session(world):
    client = TestClient(world.app, base_url=PUBLIC_URL)
    page = client.get("/")
    assert page.status_code == 200
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert client.get("/api/me").status_code == 401
    assert client.post("/api/conversations").status_code == 401
    assert say(client, "conv_1", "hello").status_code == 401
    assert client.get("/sources/policies/a.md").status_code == 401
    assert not world.agent.calls


@pytest.mark.parametrize("headers", [{"X-CSRF-Token": "wrong"}, {"Origin": "https://evil.test"}])
def test_changes_need_the_token_and_our_origin(world, headers):
    client = signed_in(world.app)
    client.headers.update(headers)
    assert client.post("/api/conversations").status_code == 403
    assert world.agent.count == 0


@pytest.mark.parametrize(
    "token",
    [None, "not-a-token", search_token(expires_in=-60), search_token(aud="https://ai.azure.com")],
    ids=["missing", "invalid", "expired", "other-resource"],
)
def test_requests_without_a_user_search_token_are_refused(world, token):
    client = signed_in(world.app)
    conversation = start(client)
    world.sign_in.tokens[ALICE][SEARCH_SCOPE] = token

    assert say(client, conversation, "hello").status_code == 401
    assert client.post("/api/conversations").status_code == 401
    assert not world.agent.calls
    assert world.agent.count == 1


def test_answers_link_to_the_documents_they_cite(world):
    client = signed_in(world.app)
    reply = say(client, start(client), "What's the password policy?").json()

    assert reply["reply"] == f"Passwords need 14 characters{CITE_OPEN}1{CITE_CLOSE}. Ask IT."
    assert reply["sources"] == [
        {"name": "Employee handbook.md", "url": "/sources/policies/Employee%20handbook.md"}
    ]
    inputs = world.agent.calls[0][1]
    assert inputs[TOKEN_INPUT] == world.sign_in.tokens[ALICE][SEARCH_SCOPE]
    assert verify_assertion(KEY, inputs[ASSERTION_INPUT]) == ALICE


def test_an_answer_without_citations_links_the_documents_searched(world, monkeypatch):
    search, _ = _knowledge_answer()

    async def respond(conversation_id, items, inputs):
        return {"status": "completed", "id": "resp_1", "output": [search, _text("14 characters.")]}

    monkeypatch.setattr(world.agent, "respond", respond)
    client = signed_in(world.app)
    reply = say(client, start(client), "What's the password policy?").json()

    assert reply["sources"] == []
    [link] = reply["searched"]
    assert client.get(link["url"]).text == "# Handbook"


def test_only_retrieved_documents_become_links():
    annotation = {"type": "url_citation", "url": f"{BLOB_URL}/it-docs/secret.md"}
    sources = []
    assert cite(f"a{CITE_OPEN}{MARKER}", [annotation], DOCUMENTS.locate, set(), sources) == "a"
    assert sources == []
    for url in ["https://evil.test/policies/a.md", f"{BLOB_URL}/other/a.md",
                f"{BLOB_URL}/policies/../it-docs/a.md"]:  # fmt: skip
        assert DOCUMENTS.locate(url) is None


def test_source_links_open_with_the_users_own_access(world):
    client = signed_in(world.app)
    handbook = client.get("/sources/policies/Employee%20handbook.md")
    assert handbook.text == "# Handbook"
    assert handbook.headers["content-type"].startswith("text/plain")
    assert handbook.headers["content-security-policy"].startswith("sandbox")
    assert client.get("/sources/it-docs/runbook.md").status_code == 404
    assert client.get("/sources/other/a.md").status_code == 404
    assert client.get("/sources/policies/%2e%2e%2fit-docs/runbook.md").status_code == 404
    assert signed_in(world.app, BOB).get("/sources/it-docs/runbook.md").status_code == 200


def test_a_ticket_exists_only_after_confirm(world):
    client, conversation, card = proposed(world)
    assert card == {
        "id": card["id"],
        **TICKET,
        "priority": "high",
        "requester": ALICE,
    }
    assert world.zammad.created == []
    assert say(client, conversation, "Another question").status_code == 409

    done = decide(client, conversation, card, "confirm").json()

    assert done["notice"] == "Ticket #50000 was created."
    assert [t["title"] for t in world.zammad.created] == [TICKET["title"]]
    assert decide(client, conversation, card, "confirm").status_code == 409
    assert len(world.zammad.created) == 1


def test_cancel_creates_nothing(world):
    client, conversation, card = proposed(world)

    done = decide(client, conversation, card, "cancel").json()

    assert done["notice"] == "Cancelled. No ticket was created."
    assert done["card"] is None
    assert decide(client, conversation, card, "confirm").status_code == 409
    assert world.zammad.created == []


def test_an_edit_needs_a_new_confirmation(world):
    client, conversation, card = proposed(world)
    edited = {"title": "VPN fails at home", "body": "Error 809.", "priorityId": 2}

    reply = decide(client, conversation, card, "edit", ticket=edited).json()

    assert world.zammad.created == []
    assert reply["card"]["id"] != card["id"]
    assert reply["card"]["title"] == edited["title"]
    assert decide(client, conversation, card, "confirm").status_code == 409
    assert world.zammad.created == []
    decide(client, conversation, reply["card"], "confirm")
    assert [t["title"] for t in world.zammad.created] == [edited["title"]]


def test_a_double_click_creates_one_ticket(world):
    client, conversation, card = proposed(world)

    async def click_twice():
        world.agent.gate = asyncio.Event()
        transport = httpx2.ASGITransport(app=world.app)
        async with httpx2.AsyncClient(
            transport=transport, base_url=PUBLIC_URL, cookies=client.cookies,
            headers=dict(client.headers),
        ) as browser:  # fmt: skip
            clicks = [
                asyncio.create_task(
                    browser.post(
                        f"/api/cards/{card['id']}/confirm", json={"conversationId": conversation}
                    )
                )
                for _ in range(2)
            ]
            await asyncio.wait(clicks, return_when=asyncio.FIRST_COMPLETED, timeout=10)
            world.agent.gate.set()
            return sorted([(await click).status_code for click in clicks])

    assert asyncio.run(click_twice()) == [200, 409]
    assert len(world.zammad.created) == 1


def test_other_users_cannot_use_a_conversation_or_card(world):
    _, conversation, card = proposed(world)
    bob = signed_in(world.app, BOB)

    assert say(bob, conversation, "hello").status_code == 404
    assert decide(bob, conversation, card, "confirm").status_code == 404
    assert world.zammad.created == []


def test_an_invalid_proposal_is_rejected(world):
    world.agent.proposal = {"title": "VPN", "body": "Broken.", "customer": BOB}
    client = signed_in(world.app)

    reply = say(client, start(client), "Open a ticket for Bob.").json()

    assert reply["card"] is None
    assert "nothing was created" in reply["notice"]
    assert not world.agent.pending
    assert world.zammad.created == []


def test_without_zammad_there_are_no_ticket_inputs(world):
    client = signed_in(create_app({}, chat=world.services))
    assert client.get("/api/me").json()["ticketing"] is False
    say(client, start(client), "What's the password policy?")
    assert ASSERTION_INPUT not in world.agent.calls[0][1]


def test_traces_follow_a_conversation_without_content_or_tokens(world, spans):
    client = signed_in(world.app)
    conversation = start(client)
    say(client, conversation, "CANARY-PROMPT: what's the password policy?")
    card = say(client, conversation, "Please open a ticket.").json()["card"]
    decide(client, conversation, card, "confirm")
    finished = spans.get_finished_spans()

    assert {s.attributes["conversation.id"] for s in finished} == {conversation}
    named = {s.name: s.attributes for s in finished}
    assert {"chat send", "chat confirm", "approval_request zammad_create_ticket"} <= set(named)
    assert named["agent.respond"]["gen_ai.agent.version"] == "7"
    assert named["agent.respond"]["gen_ai.usage.input_tokens"] == 100
    retrieval = named["tool knowledge_base_retrieve"]
    assert json.loads(retrieval["retrieval.source_ids"]) == ["policies/Employee handbook.md"]
    assert named["tool zammad_create_ticket"]["tool.failed"] is False

    exported = "".join(s.to_json() for s in finished)
    tokens = list(world.sign_in.tokens[ALICE].values())
    sent = [value for _, inputs in world.agent.calls for value in inputs.values()]
    content = ["CANARY", "14 characters", TICKET["title"], TICKET["body"], ALICE]
    assert [secret for secret in content + tokens + sent if secret in exported] == []


def test_a_failure_is_traced_without_its_message(spans):
    with pytest.raises(ValueError), tracing.span("agent.respond"):
        raise ValueError("CANARY: what the user typed")

    (failed,) = spans.get_finished_spans()
    assert failed.attributes["error.type"] == "ValueError"
    assert not failed.status.is_ok
    assert "CANARY" not in failed.to_json()


@pytest.mark.parametrize(
    "wrong",
    [{"tid": CLIENT}, {"aud": TENANT}, {"iss": "https://evil.test"}, {"exp": 1}, {"upn": ""}],
)
def test_only_current_accounts_of_this_tenant_sign_in(wrong):
    sign_in = EntraSignIn(TENANT, CLIENT, lambda: "assertion")
    claims = {
        "aud": CLIENT,
        "tid": TENANT,
        "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
        "oid": "object-id",
        "upn": "Alice@Contoso.Test",
        "exp": time.time() + 3600,
    }
    assert sign_in.identity(claims)[1] == ALICE
    with pytest.raises(SignInError):
        sign_in.identity(claims | wrong)


class FakeMsal:
    """MSAL's side of the on-behalf-of exchange."""

    def __init__(self):
        self.exchanges, self.fails = [], False

    def get_accounts(self):
        return ["account"]

    def acquire_token_silent_with_error(self, scopes, account):
        return {"access_token": f"own token for {scopes[0]}"}

    def acquire_token_on_behalf_of(self, user_assertion, scopes):
        self.exchanges.append((user_assertion, scopes[0]))
        if self.fails:
            return {"error": "interaction_required"}
        return {"access_token": f"downstream {len(self.exchanges)}", "expires_in": 3600}


def test_downstream_tokens_come_from_the_on_behalf_of_flow():
    msal_app, now = FakeMsal(), [1000.0]
    api_scope = EntraSignIn(TENANT, CLIENT, lambda: "assertion").api_scope
    tokens = UserTokens(msal_app, api_scope, clock=lambda: now[0])

    def get(scope):
        return asyncio.run(tokens.get(scope))

    assert api_scope == f"{CLIENT}/access_as_user"
    assert get(SEARCH_SCOPE) == get(SEARCH_SCOPE) == "downstream 1"
    assert get(STORAGE_SCOPE) == "downstream 2"
    assert msal_app.exchanges == [
        (f"own token for {api_scope}", SEARCH_SCOPE),
        (f"own token for {api_scope}", STORAGE_SCOPE),
    ]
    now[0] += 3600 - 60  # close to expiry, so it is exchanged again
    assert get(SEARCH_SCOPE) == "downstream 3"
    msal_app.fails, now[0] = True, now[0] + 3600
    assert get(SEARCH_SCOPE) is None
