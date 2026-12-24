"""Read-only common administration projections for Foundation."""

import json
from typing import Literal

from anyio import to_thread
from fastapi import Query, Request, Response

from . import __version__
from .account_admin import AccountAdmin
from .audit_evidence import audit_export, audit_search, request_chain, sanitized_detail
from .auth import require_current_authority
from .configuration_portability_v2 import (
    V2ImportInput,
    V2PreviewInput,
    export_v2,
    import_v2,
    preview_v2,
)
from .configuration_preview import preview_configuration
from .db import audit
from .display_timezone import admin_projection, update_default
from .errors import GrantError
from .foundation_delivery import notification_destinations
from .limits import TEST_MAILS
from .management_access import client_address
from .management_access import read as read_access
from .management_access import update as update_access
from .models import (
    AdminDisplayTimezoneUpdate,
    ManagementAccessUpdate,
    NewUser,
    PasswordReset,
    RoleChange,
)
from .operational_readiness import operational_readiness
from .operations import operations_summary


def _display_timezone_default(app) -> str:
    with app.state.db.transaction(write=False) as conn:
        return admin_projection(conn)["default"]


def register_admin(app, actor):
    accounts = AccountAdmin(app.state.db)

    @app.get("/api/v1/admin/info")
    def info(request: Request):
        actor(request).require_admin()
        return {
            "facts": [
                {"id": "version", "label": "Version", "value": __version__},
                {
                    "id": "deployment",
                    "label": "Deployment",
                    "value": "Single organization; development candidate",
                },
                {"id": "time", "label": "Stored time", "value": "UTC"},
                {
                    "id": "display_timezone_default",
                    "label": "Default display timezone",
                    "value": _display_timezone_default(app),
                },
                {"id": "origin", "label": "Service origin", "value": app.state.settings.origin},
            ]
        }

    @app.get("/api/v1/admin/display-timezone")
    def display_timezone(request: Request):
        principal = actor(request)
        principal.require_admin()
        with app.state.db.transaction(write=False) as conn:
            require_current_authority(conn, principal)
            return admin_projection(conn)

    @app.put("/api/v1/admin/display-timezone")
    def update_display_timezone(body: AdminDisplayTimezoneUpdate, request: Request):
        principal = actor(request)
        principal.require_admin()
        with app.state.db.transaction() as conn:
            require_current_authority(conn, principal)
            return update_default(
                conn,
                actor_id=principal.id,
                timezone=body.timezone,
                expected_timezone=body.expected_timezone,
            )

    @app.get("/api/v1/admin/users")
    def users(request: Request):
        return accounts.users(actor(request))

    @app.post("/api/v1/admin/users", status_code=201)
    def create_user(body: NewUser, request: Request):
        principal = actor(request)
        principal.require_admin()
        return app.state.auth.create_user(
            body.username, body.email, body.password, body.role, principal
        )

    @app.post("/api/v1/admin/users/{ident}/disable")
    def disable_user(ident: str, request: Request):
        return accounts.set_enabled(actor(request), ident, False)

    @app.post("/api/v1/admin/users/{ident}/enable")
    def enable_user(ident: str, request: Request):
        return accounts.set_enabled(actor(request), ident, True)

    @app.put("/api/v1/admin/users/{ident}/role")
    def change_role(ident: str, body: RoleChange, request: Request):
        return accounts.set_role(actor(request), ident, body.role, body.expected_role)

    @app.post("/api/v1/admin/users/{ident}/password")
    def reset_password(ident: str, body: PasswordReset, request: Request):
        return accounts.reset_password(actor(request), ident, body.new_password)

    @app.post("/api/v1/admin/users/{ident}/mfa-reset")
    def reset_mfa(ident: str, request: Request):
        return accounts.reset_mfa(actor(request), ident)

    @app.delete("/api/v1/admin/users/{ident}/sessions")
    def revoke_user_sessions(ident: str, request: Request):
        return accounts.revoke_user_sessions(actor(request), ident)

    @app.get("/api/v1/admin/sessions")
    def sessions(request: Request):
        return accounts.sessions(actor(request))

    @app.delete("/api/v1/admin/sessions/{session_id}")
    def revoke_session(session_id: str, request: Request):
        return accounts.revoke_session(actor(request), session_id)

    @app.get("/api/v1/admin/management-access")
    def management_access(request: Request):
        return read_access(
            app.state.db, actor(request), client_address(request, app.state.settings),
        )

    @app.put("/api/v1/admin/management-access")
    def update_management_access(body: ManagementAccessUpdate, request: Request):
        return update_access(
            app.state.db, actor(request), client_address(request, app.state.settings), body,
        )

    @app.get("/api/v1/admin/audit")
    def audits(request: Request):
        from .identity_routes import iso

        principal = actor(request)
        principal.require_admin()
        with app.state.db.transaction(write=False) as conn:
            require_current_authority(conn, principal)
            rows = conn.execute(
                "SELECT * FROM audit ORDER BY at DESC,id DESC LIMIT 200"
            ).fetchall()
        # Retain the Foundation AuditList adapter shape but do not leak
        # untrusted free-text audit details into that older projection.
        import json

        return [
            {
                "id": row["id"],
                "timestamp": iso(row["at"]),
                "action": row["action"],
                "actor": row["actor"],
                "reference": row["request_id"] or "",
                "summary": json.dumps(sanitized_detail(row["detail"]), sort_keys=True),
            }
            for row in rows
        ]

    @app.get("/api/v1/admin/audit/search")
    def search_audit(
        request: Request,
        limit: int = Query(50, ge=1, le=100),
        offset: int = Query(0, ge=0, le=100000),
        action: str | None = Query(None, max_length=128),
        actor_id: str | None = Query(None, alias="actor", max_length=128),
        request_id: str | None = Query(None, max_length=100),
        search: str = Query("", max_length=100),
        since: float | None = Query(None, ge=0),
        until: float | None = Query(None, ge=0),
    ):
        return audit_search(
            app.state.db, actor(request),
            limit=limit, offset=offset, action=action, actor=actor_id,
            request_id=request_id, search=search, since=since, until=until,
        )

    @app.get("/api/v1/admin/audit/export")
    def export_audit(
        request: Request,
        format: Literal["csv", "json"] = "json",
        limit: int = Query(1000, ge=1, le=1000),
        offset: int = Query(0, ge=0, le=100000),
        action: str | None = Query(None, max_length=128),
        actor_id: str | None = Query(None, alias="actor", max_length=128),
        request_id: str | None = Query(None, max_length=100),
        search: str = Query("", max_length=100),
        since: float | None = Query(None, ge=0),
        until: float | None = Query(None, ge=0),
    ):
        content = audit_export(
            app.state.db, actor(request),
            fmt=format, limit=limit, offset=offset,
            action=action, actor=actor_id, request_id=request_id,
            search=search, since=since, until=until,
        )
        return Response(
            content=content,
            media_type="text/csv; charset=utf-8" if format == "csv" else "application/json",
            headers={
                "Content-Disposition": f'attachment; filename="grant-audit-export.{format}"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/api/v1/admin/audit/chain/{ident}")
    def audit_chain(ident: str, request: Request):
        return request_chain(app.state.db, actor(request), ident)

    @app.post("/api/v1/admin/configuration/preview")
    def configuration_import_preview(payload: dict, request: Request):
        return preview_configuration(app.state.db, actor(request), payload)

    @app.get("/api/v1/admin/configuration/export-v2")
    def export_configuration_v2(request: Request):
        return Response(
            content=json.dumps(
                export_v2(app.state.db, actor(request)),
                ensure_ascii=False, separators=(",", ":"),
            ),
            media_type="application/json",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": 'attachment; filename="grant-configuration-v2.json"',
            },
        )

    @app.post("/api/v1/admin/configuration/preview-v2")
    def preview_configuration_v2(body: V2PreviewInput, request: Request):
        return preview_v2(app.state.db, actor(request), body)

    @app.post("/api/v1/admin/configuration/import-v2", status_code=201)
    def import_configuration_v2(body: V2ImportInput, request: Request):
        return import_v2(app.state.db, app.state.core, actor(request), body)

    @app.get("/api/v1/admin/operations")
    def operations(request: Request):
        principal = actor(request)
        principal.require_admin()
        # Operations reads the authorized persisted snapshot. Lifecycle
        # maintenance must not be triggered by opening this summary.
        with app.state.db.transaction(write=False) as conn:
            require_current_authority(conn, principal)
        return operations_summary(app.state.db, principal)

    @app.get("/api/v1/admin/notification-destinations")
    def foundation_notification_destinations(request: Request):
        return notification_destinations(
            app.state.db, actor(request),
            smtp_configured=bool(app.state.settings.smtp_host),
        )

    @app.get("/api/v1/admin/operational-readiness")
    def read_operational_readiness(request: Request):
        return operational_readiness(app.state.db, actor(request))

    @app.get("/api/v1/admin/health")
    def health(request: Request):
        actor(request).require_admin()
        with app.state.db.transaction(write=False) as conn:
            failed = conn.execute("SELECT count(*) FROM outbox WHERE state='FAILED'").fetchone()[0]
            paused = (
                conn.execute("SELECT value FROM runtime WHERE key='paused'").fetchone()[0] == "1"
            )
        smtp = bool(app.state.settings.smtp_host)
        return {
            "status": "healthy" if smtp and not failed and not paused else "degraded",
            "checks": [
                {"id": "database", "label": "Approval database", "status": "healthy"},
                {
                    "id": "mail",
                    "label": "SMTP configured",
                    "status": "healthy" if smtp else "degraded",
                },
                {
                    "id": "delivery",
                    "label": "Failed deliveries",
                    "status": "degraded" if failed else "healthy",
                    "detail": str(failed),
                },
                {
                    "id": "recovery",
                    "label": "Recovery pause",
                    "status": "degraded" if paused else "healthy",
                },
            ],
        }

    @app.get("/api/v1/openapi.json")
    def schema(request: Request):
        actor(request).require_admin()
        return app.openapi()

    @app.post("/api/v1/admin/mail-test")
    async def mail_test(request: Request):
        return await to_thread.run_sync(send_mail_test, request, limiter=TEST_MAILS)

    def send_mail_test(request: Request):
        from .db import json_text, uid
        from .transport import require_transport_unpaused, send_email

        principal = actor(request)
        principal.require_admin()
        app.state.auth.rate("mail-test:" + principal.id, 5, 60)
        user = app.state.auth.user(principal)
        # Revocation or role changes after session validation must not leave
        # the test-mail endpoint with authority to send a new message.
        with app.state.db.transaction(write=False) as conn:
            require_current_authority(conn, principal)
            require_transport_unpaused(conn)
        event_id = uid()
        payload = json_text(
            {
                "subject": "[Grant] Delivery configuration test",
                "body": "This is a test notification. It does not approve or execute any action.",
            }
        )
        try:
            send_email(app.state.settings, {"email": user["email"]}, payload, event_id)
        except Exception as exc:
            raise GrantError("EMAIL_TEST_FAILED", 502) from exc
        with app.state.db.transaction() as conn:
            audit(conn, None, principal.id, "email.test_accepted", {"event_id": event_id})
        return {"smtp_accepted": True, "event_id": event_id}
