"""Everything a page of requests shows from other tables, read once for the whole page.

Reading it request by request cost seven queries each. A full inbox took 700, and every
one of them handed the processor to another request and waited to get it back.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable


class RequestRecords:
    def __init__(self, conn: sqlite3.Connection, rows: Iterable[sqlite3.Row]):
        rows = list(rows)
        self.conn, requests = conn, [row["id"] for row in rows]
        self.plans = {row["id"]: json.loads(row["approval_plan"] or "null") for row in rows}
        self.versions = self._named(
            "SELECT id,version FROM profile_versions", {row["profile_version_id"] for row in rows})
        self.integrations = self._named(
            "SELECT id,name FROM integrations",
            {row["integration_id"] for row in rows if not row["requester_id"]})
        self.groups = self._named(
            "SELECT id,name FROM approver_groups",
            {plan.get("group_id") for plan in self.plans.values() if plan})
        self.decisions = self._listed(
            """SELECT d.request_id,d.actor_id,u.username AS actor_name,d.decision,d.reason,d.decided_at
               FROM request_decisions d LEFT JOIN users u ON u.id=d.actor_id
               WHERE d.request_id IN (SELECT value FROM json_each(?))
               ORDER BY d.decided_at,d.actor_id""", requests)
        self.deliveries = self._listed(
            """SELECT request_id,id,kind,revision,state,attempts,last_error,delivered_at FROM outbox
               WHERE request_id IN (SELECT value FROM json_each(?)) ORDER BY created_at,id""",
            requests)
        self.escalations = self._listed(
            """SELECT request_id,target_user_id,target_group_id,target_members,due_at,fired_at
               FROM escalations WHERE request_id IN (SELECT value FROM json_each(?))""", requests)
        people = {row["requester_id"] for row in rows} | {row["approver_id"] for row in rows}
        for plan in self.plans.values():
            people.update((plan or {}).get("members", ()))
        self.people = self._named("SELECT id,username FROM users", people)
        self.represents: dict[str, list[str]] = {}

    def _named(self, query: str, wanted: set) -> dict:
        wanted.discard(None)
        return dict(map(tuple, self.conn.execute(
            query + " WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(wanted)),),
        ))) if wanted else {}

    def _listed(self, query: str, requests: list[str]) -> dict[str, list[dict]]:
        found: dict[str, list[dict]] = defaultdict(list)
        for record in self.conn.execute(query, (json.dumps(requests),)):
            item = dict(record)
            found[item.pop("request_id")].append(item)
        return found

    def requested_by(self, row: sqlite3.Row) -> str:
        """Name the person or the connected system that submitted this request."""
        if row["requester_id"] in self.people:
            return self.people[row["requester_id"]]
        if row["integration_id"] not in self.integrations:
            self.integrations.update(
                self._named("SELECT id,name FROM integrations", {row["integration_id"]}))
        return self.integrations[row["integration_id"]] + " (connected system)"

    def represented(self, actor_id: str, members: list[str], now: float) -> str | None:
        """The seat this person fills: their own or that of someone who delegated to them."""
        if actor_id in members:
            return actor_id
        if actor_id not in self.represents:
            self.represents[actor_id] = delegators(self.conn, actor_id, now)
        return next((name for name in self.represents[actor_id] if name in members), None)


def delegators(conn: sqlite3.Connection, actor_id: str, now: float) -> list[str]:
    return [row[0] for row in conn.execute(
        """SELECT d.delegator_id FROM delegations d
           JOIN users original ON original.id=d.delegator_id AND original.enabled=1
           WHERE d.substitute_id=? AND d.revoked_at IS NULL
             AND d.starts_at<=? AND d.ends_at>?
           ORDER BY d.created_at DESC""", (actor_id, now, now))]
