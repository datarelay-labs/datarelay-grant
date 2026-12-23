"""Networks from which administrators may use Grant.

The list limits administrator accounts only. Requesters, approvers, emailed
decisions and integration tokens are never affected, so narrowing management
access cannot stop an approval. An empty list means no restriction.
"""

from __future__ import annotations

import ipaddress
import json
import sqlite3

from fastapi import Request

from .auth import Principal, require_current_authority
from .config import Settings
from .db import Database, audit, json_text
from .errors import GrantError
from .models import ManagementAccessUpdate

KEY = "management_access"
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def _peer(request: Request) -> str:
    return request.client.host if request.client else ""


def _parse(value: str) -> Address | None:
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    # A dual-stack proxy may report an IPv4 client as ::ffff:a.b.c.d.
    return getattr(address, "ipv4_mapped", None) or address


def client_address(request: Request, settings: Settings) -> Address | None:
    """Return the client address only when the installation can vouch for it.

    Grant listens on loopback behind the operator's reverse proxy, so the peer
    is the proxy. ``X-Forwarded-For`` is used only if the operator declared that
    proxy trusted, and then only its last entry: earlier ones come from the
    client and can be forged.
    """
    if not settings.trust_proxy_client_address:
        return None
    peer = _parse(_peer(request))
    if peer is None or not peer.is_loopback:
        return None
    forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
    return _parse(forwarded.rsplit(",", 1)[-1]) if forwarded else None


def _load(conn: sqlite3.Connection) -> tuple[int, list]:
    row = conn.execute("SELECT value FROM runtime WHERE key=?", (KEY,)).fetchone()
    if row is None:
        return 0, []
    stored = json.loads(row[0])
    revision, networks = stored["revision"], stored["networks"]
    if type(revision) is not int or not isinstance(networks, list):
        raise ValueError("Invalid stored management access")
    return revision, [ipaddress.ip_network(item) for item in networks]


def _allowed(address: Address | None, networks: list) -> bool:
    return address is not None and any(address in network for network in networks)


def permits(conn: sqlite3.Connection, role: str, address: Address | None) -> bool:
    """Whether this account may sign in or act from this address."""
    if role != "admin":
        return True
    try:
        _revision, networks = _load(conn)
    except (ValueError, KeyError, TypeError):
        return False  # A damaged restriction must not become no restriction.
    return not networks or _allowed(address, networks)


def require_permitted(db: Database, actor: Principal, address: Address | None) -> None:
    if actor.role != "admin":
        return
    with db.transaction(write=False) as conn:
        if not permits(conn, actor.role, address):
            raise GrantError("MANAGEMENT_NETWORK_DENIED", 403)


def is_enforced(conn: sqlite3.Connection) -> bool:
    try:
        return bool(_load(conn)[1])
    except (ValueError, KeyError, TypeError):
        return True


def _projection(revision: int, networks: list, address: Address | None) -> dict:
    return {
        "networks": [str(network) for network in networks],
        "revision": revision,
        "enforced": bool(networks),
        "client_address": str(address) if address else None,
        "address_verified": address is not None,
    }


def read(db: Database, actor: Principal, address: Address | None) -> dict:
    actor.require_admin()
    with db.transaction(write=False) as conn:
        require_current_authority(conn, actor)
        revision, networks = _load(conn)
    return _projection(revision, networks, address)


def _store(conn: sqlite3.Connection, actor_id: str, revision: int, networks: list) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO runtime(key,value) VALUES(?,?)",
        (KEY, json_text({"revision": revision, "networks": [str(item) for item in networks]})),
    )
    audit(conn, None, actor_id, "management_access.changed", {
        "revision": revision, "network_count": len(networks), "enabled": bool(networks),
    })


def update(
    db: Database, actor: Principal, address: Address | None, body: ManagementAccessUpdate,
) -> dict:
    actor.require_admin()
    networks = sorted(
        {ipaddress.ip_network(item) for item in body.networks},
        key=lambda item: (item.version, item),
    )
    with db.transaction() as conn:
        require_current_authority(conn, actor)
        revision, _current = _load(conn)
        if revision != body.expected_revision:
            raise GrantError("MANAGEMENT_ACCESS_STALE", 409)
        if networks and address is None:
            raise GrantError("MANAGEMENT_ADDRESS_UNVERIFIED", 409)
        if networks and not _allowed(address, networks):
            raise GrantError("MANAGEMENT_NETWORK_WOULD_LOCK_OUT", 409)
        _store(conn, actor.id, revision + 1, networks)
    return _projection(revision + 1, networks, address)


def clear_as_local_operator(db: Database) -> None:
    """Break-glass for a restriction that no longer matches any administrator."""
    with db.transaction() as conn:
        try:
            revision = _load(conn)[0]
        except (ValueError, KeyError, TypeError):
            revision = 0
        _store(conn, "local-operator", revision + 1, [])
