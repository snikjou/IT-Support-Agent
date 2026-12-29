"""One-time confirmations for ticket creation.

The web backend records a confirmation when the user clicks Confirm, and the ticket guard consumes
it before it creates anything. A confirmation covers one user and one exact ticket, so an edited
ticket needs a new confirmation and a double click creates one ticket.
"""

import asyncio
import hashlib
import json
import time
from collections.abc import Callable

from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError, ResourceModifiedError
from azure.data.tables import TableClient, UpdateMode

LIFETIME_SECONDS = 300
PRIORITIES = {1: "low", 2: "normal", 3: "high"}


class InvalidTicketError(ValueError):
    pass


def normalize_ticket(args: object) -> dict:
    """The only fields a ticket may carry. Confirmation and creation both use this form."""
    if not isinstance(args, dict) or set(args) - {"title", "body", "priorityId"}:
        raise InvalidTicketError("A ticket takes only a title, a body and a priorityId.")
    title, body = args.get("title"), args.get("body")
    priority = args.get("priorityId", 2)
    if not isinstance(title, str) or not 3 <= len(title.strip()) <= 200:
        raise InvalidTicketError("The title must be 3 to 200 characters.")
    if not isinstance(body, str) or not 3 <= len(body.strip()) <= 5000:
        raise InvalidTicketError("The description must be 3 to 5000 characters.")
    if isinstance(priority, bool) or priority not in PRIORITIES:
        raise InvalidTicketError("priorityId must be 1 (low), 2 (normal) or 3 (high).")
    return {"title": title.strip(), "body": body.strip(), "priorityId": int(priority)}


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _ticket_digest(args: object) -> str:
    return _digest(json.dumps(normalize_ticket(args), sort_keys=True, ensure_ascii=True))


class MemoryConfirmations:
    """For tests and local runs. It works for a single process only."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._records: dict[tuple[str, str], dict] = {}

    async def confirm(self, user: str, confirmation_id: str, args: object) -> bool:
        """Records a confirmation; False if this confirmation id was already used."""
        key = (_digest(user), _digest(confirmation_id))
        if key in self._records:
            return False
        self._records[key] = {
            "ticket": _ticket_digest(args),
            "expires": self._clock() + LIFETIME_SECONDS,
            "used": False,
        }
        return True

    async def consume(self, user: str, args: object) -> bool:
        owner, ticket = _digest(user), _ticket_digest(args)
        for (partition, _), record in self._records.items():
            if (
                partition == owner
                and record["ticket"] == ticket
                and not record["used"]
                and record["expires"] > self._clock()
            ):
                record["used"] = True
                return True
        return False


class TableConfirmations:
    """Confirmations in Azure Table Storage, shared by all replicas. Holds hashes only."""

    def __init__(self, table: TableClient, clock: Callable[[], float] = time.time):
        self._table = table
        self._clock = clock

    async def confirm(self, user: str, confirmation_id: str, args: object) -> bool:
        entity = {
            "PartitionKey": _digest(user),
            "RowKey": _digest(confirmation_id),
            "Ticket": _ticket_digest(args),
            "Expires": int(self._clock()) + LIFETIME_SECONDS,
            "Used": False,
        }
        try:
            await asyncio.to_thread(self._table.create_entity, entity)
        except ResourceExistsError:
            return False
        return True

    async def consume(self, user: str, args: object) -> bool:
        return await asyncio.to_thread(self._consume, _digest(user), _ticket_digest(args))

    def _consume(self, owner: str, ticket: str) -> bool:
        found = self._table.query_entities(
            "PartitionKey eq @owner and Ticket eq @ticket and Used eq false and Expires gt @now",
            parameters={"owner": owner, "ticket": ticket, "now": int(self._clock())},
        )
        for entity in found:
            entity["Used"] = True
            try:
                # Only one caller wins: the update fails if the record changed since the query.
                self._table.update_entity(
                    entity,
                    mode=UpdateMode.REPLACE,
                    etag=entity.metadata["etag"],
                    match_condition=MatchConditions.IfNotModified,
                )
            except ResourceModifiedError:
                continue
            return True
        return False
