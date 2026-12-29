import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from azure.core.exceptions import ResourceExistsError, ResourceModifiedError
from fastapi.testclient import TestClient

from app.confirmations import (
    LIFETIME_SECONDS,
    InvalidTicketError,
    MemoryConfirmations,
    TableConfirmations,
)
from app.main import create_app
from app.ticket_guard import NOT_FOUND, REQUIRED_UPSTREAM, TOOLS, GuardError, TicketGuard
from app.ticket_identity import ASSERTION_HEADER, IdentityError, issue_assertion, verify_assertion
from app.zammad_upstream import UpstreamError

KEY = "k" * 64
TOKEN = "t" * 64
ALICE, BOB, AGENT = "alice@contoso.test", "bob@contoso.test", "agent@contoso.test"
TICKET = {"title": "VPN fails", "body": "Error 809 since this morning.", "priorityId": 3}


class FakeZammad:
    """Zammad's own visibility: agents see every ticket, customers their organization's."""

    def __init__(self):
        self.users = {ALICE: 5, BOB: 6, AGENT: 9}
        self.tickets = [
            {"id": 1, "title": "Alice's laptop", "customer_id": 5},
            {"id": 2, "title": "Bob's salary login", "customer_id": 6},
            {"id": 3, "title": "Agent's own", "customer_id": 9},
        ]
        self.created = []

    @asynccontextmanager
    async def session(self, user):
        yield FakeSession(self, user)


class FakeSession:
    def __init__(self, zammad, user):
        self.zammad, self.user = zammad, user

    async def tool_schemas(self):
        return {
            name: {"properties": {p: {} for p in parameters}}
            for name, parameters in REQUIRED_UPSTREAM.items()
        }

    async def call(self, tool, args):
        me = self.zammad.users.get(self.user)
        if me is None:
            raise UpstreamError("401")
        if tool == "zammad_whoami":
            return {"id": me, "login": self.user, "email": self.user}
        if tool == "zammad_list_tickets":
            start = (args["page"] - 1) * args["perPage"]
            return self.zammad.tickets[start : start + args["perPage"]]
        if tool == "zammad_get_ticket":
            for ticket in self.zammad.tickets:
                if ticket["id"] == args["ticketId"]:
                    articles = [
                        {"body": "<p>It <b>broke</b></p>", "content_type": "text/html",
                         "internal": False, "sender": "Customer"},
                        {"body": "internal note", "internal": True, "sender": "Agent"},
                    ]  # fmt: skip
                    return {"ticket": ticket, "articles": articles}
            raise UpstreamError("404")
        ticket = {
            "id": 100 + len(self.zammad.created),
            "number": str(50000 + len(self.zammad.created)),
            "title": args["title"],
            "customer_id": me,
        }
        self.zammad.created.append(ticket)
        return ticket


def run(awaitable):
    return asyncio.run(awaitable)


def refused(awaitable) -> str:
    with pytest.raises(GuardError) as caught:
        run(awaitable)
    return str(caught.value)


@pytest.fixture
def zammad():
    return FakeZammad()


@pytest.fixture
def store():
    return MemoryConfirmations()


@pytest.mark.parametrize("user, ticket_id", [(ALICE, 1), (AGENT, 3)])
def test_lists_only_the_users_own_tickets(zammad, store, user, ticket_id):
    listed = run(TicketGuard(zammad, store).call(user, "zammad_list_tickets", {}))
    assert [t["id"] for t in listed["tickets"]] == [ticket_id]
    assert listed["complete"]


def test_lists_newest_first_across_pages(zammad, store):
    zammad.tickets = [{"id": n, "customer_id": 5} for n in range(1, 151)]
    listed = run(TicketGuard(zammad, store).call(ALICE, "zammad_list_tickets", {}))
    assert listed["total"] == 150
    assert listed["tickets"][0]["id"] == 150


@pytest.mark.parametrize("user", [ALICE, AGENT])
def test_other_users_tickets_look_missing(zammad, store, user):
    guard = TicketGuard(zammad, store)
    assert refused(guard.call(user, "zammad_get_ticket", {"ticketId": 2})) == NOT_FOUND
    assert refused(guard.call(user, "zammad_get_ticket", {"ticketId": 999})) == NOT_FOUND


def test_get_returns_public_messages_as_text(zammad, store):
    ticket = run(TicketGuard(zammad, store).call(ALICE, "zammad_get_ticket", {"ticketId": 1}))
    assert [m["text"] for m in ticket["messages"]] == ["It broke"]


def test_unknown_zammad_account_is_refused(zammad, store):
    guard = TicketGuard(zammad, store)
    assert "wasn't found" in refused(guard.call("eve@contoso.test", "zammad_list_tickets", {}))


def test_no_ticket_without_a_confirmation_of_exactly_that_ticket(zammad, store):
    guard = TicketGuard(zammad, store)
    refused(guard.call(ALICE, "zammad_create_ticket", TICKET))
    run(store.confirm(BOB, "bob-approval", TICKET))
    refused(guard.call(ALICE, "zammad_create_ticket", TICKET))
    run(store.confirm(ALICE, "approval-1", TICKET))
    refused(guard.call(ALICE, "zammad_create_ticket", {**TICKET, "priorityId": 1}))
    assert zammad.created == []

    created = run(guard.call(ALICE, "zammad_create_ticket", TICKET))
    assert created["id"] == 100
    refused(guard.call(ALICE, "zammad_create_ticket", TICKET))
    assert [t["customer_id"] for t in zammad.created] == [5]


def test_a_double_click_records_one_confirmation(zammad, store):
    assert run(store.confirm(ALICE, "approval-1", TICKET))
    assert not run(store.confirm(ALICE, "approval-1", TICKET))
    guard = TicketGuard(zammad, store)
    run(guard.call(ALICE, "zammad_create_ticket", TICKET))
    refused(guard.call(ALICE, "zammad_create_ticket", TICKET))
    assert len(zammad.created) == 1


def test_confirmations_expire(zammad):
    now = [1000.0]
    store = MemoryConfirmations(clock=lambda: now[0])
    run(store.confirm(ALICE, "approval-1", TICKET))
    now[0] += LIFETIME_SECONDS + 1
    refused(TicketGuard(zammad, store).call(ALICE, "zammad_create_ticket", TICKET))
    assert zammad.created == []


@pytest.mark.parametrize(
    "extra",
    [{"customer": BOB}, {"group": "HR"}, {"priorityId": 4}, {"priorityId": True}, {"title": "a"}],
)
def test_ticket_fields_are_restricted(zammad, store, extra):
    with pytest.raises(InvalidTicketError):
        run(TicketGuard(zammad, store).call(ALICE, "zammad_create_ticket", {**TICKET, **extra}))
    assert zammad.created == []


class FakeTable:
    def __init__(self):
        self.rows, self.conflict = {}, False

    def create_entity(self, entity):
        key = (entity["PartitionKey"], entity["RowKey"])
        if key in self.rows:
            raise ResourceExistsError()
        self.rows[key] = dict(entity, etag=1)

    def query_entities(self, query_filter, parameters):
        class Entity(dict):
            pass

        for row in self.rows.values():
            if (
                row["PartitionKey"] == parameters["owner"]
                and row["Ticket"] == parameters["ticket"]
                and not row["Used"]
                and row["Expires"] > parameters["now"]
            ):
                entity = Entity(row)
                entity.metadata = {"etag": row["etag"]}
                yield entity

    def update_entity(self, entity, mode, etag, match_condition):
        key = (entity["PartitionKey"], entity["RowKey"])
        if self.conflict or self.rows[key]["etag"] != etag:
            raise ResourceModifiedError()
        self.rows[key] = dict(entity, etag=etag + 1)


def test_table_confirmations_are_consumed_once():
    table = FakeTable()
    store = TableConfirmations(table)
    assert run(store.confirm(ALICE, "approval-1", TICKET))
    assert not run(store.confirm(ALICE, "approval-1", TICKET))
    table.conflict = True  # Another replica changed the record first.
    assert not run(store.consume(ALICE, TICKET))
    table.conflict = False
    assert run(store.consume(ALICE, TICKET))
    assert not run(store.consume(ALICE, TICKET))


def test_assertion_names_the_user():
    token = issue_assertion(KEY, "Alice@Contoso.Test", now=None)
    assert verify_assertion(KEY, token) == ALICE


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        "{{ticket_assertion}}",
        issue_assertion("x" * 64, ALICE),
        issue_assertion(KEY, ALICE, now=0),
    ],
)
def test_bad_assertions_are_refused(token):
    with pytest.raises(IdentityError):
        verify_assertion(KEY, token)


ENV = {"MCP_HTTP_TOKEN": TOKEN, "TICKET_ASSERTION_KEY": KEY}


def rpc(client, method, params, **headers):
    return client.post(
        "/mcp-guard",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        headers={"Accept": "application/json, text/event-stream", **headers},
    )


def test_guard_over_http(zammad, store):
    bearer = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(create_app(ENV, upstream=zammad, confirmations=store)) as client:
        assert rpc(client, "tools/list", {}).status_code == 401
        assert rpc(client, "tools/list", {}, Authorization="Bearer wrong").status_code == 401
        listed = rpc(client, "tools/list", {}, **bearer).json()["result"]["tools"]
        assert [t["name"] for t in listed] == [t.name for t in TOOLS]

        call = {"name": "zammad_list_tickets", "arguments": {}}
        anonymous = rpc(client, "tools/call", call, **bearer).json()["result"]
        assert anonymous["isError"]

        signed_in = {**bearer, ASSERTION_HEADER: issue_assertion(KEY, ALICE)}
        result = rpc(client, "tools/call", call, **signed_in).json()["result"]
        assert not result["isError"]
        assert [t["id"] for t in json.loads(result["content"][0]["text"])["tickets"]] == [1]
        assert client.get("/healthz/tickets").status_code == 200


def test_ticket_calls_are_traced_by_conversation_without_content(zammad, store, spans):
    run(store.confirm(ALICE, "approval-1", TICKET))
    signed_in = {
        "Authorization": f"Bearer {TOKEN}",
        ASSERTION_HEADER: issue_assertion(KEY, ALICE, "conv_9"),
    }
    create = {"name": "zammad_create_ticket", "arguments": TICKET}
    other = {"name": "zammad_get_ticket", "arguments": {"ticketId": 2}}
    with TestClient(create_app(ENV, upstream=zammad, confirmations=store)) as client:
        rpc(client, "tools/call", create, **signed_in)
        rpc(client, "tools/call", other, **signed_in)

    created, denied = spans.get_finished_spans()
    assert dict(created.attributes) == {
        "gen_ai.tool.name": "zammad_create_ticket",
        "conversation.id": "conv_9",
        "tool.outcome": "ok",
        "ticket.number": "50000",
    }
    assert denied.attributes["tool.outcome"] == "refused"
    assert "VPN" not in created.to_json() + denied.to_json()


def test_without_zammad_there_is_no_guard():
    with TestClient(create_app({})) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/healthz/tickets").status_code == 404
        assert rpc(client, "tools/list", {}).status_code == 404


def test_guard_needs_its_secrets(zammad, store):
    with pytest.raises(RuntimeError):
        create_app({"MCP_HTTP_TOKEN": TOKEN}, upstream=zammad, confirmations=store)
