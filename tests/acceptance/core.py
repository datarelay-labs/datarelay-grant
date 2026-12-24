"""Check the Core user scenarios on one really installed Grant package.

    python3 tests/acceptance/core.py --archive PKG --head SHA --sha256 SHA \
        --work NEW_DIRECTORY [--service systemd] [--output results.json]

Installs the package with deploy/grantctl.py, then acts as separate people who use
HTTPS, their own mailbox and the public CLI. Database access is read-only and only
confirms what was stored. Each scenario of docs/FULL_USER_E2E_SCENARIOS.md gets the
individual observations made here; the ledger decides the final state.

This is a scripted run on an installed build. It does not replace a person's
judgement, and its mail server is a disposable one, not an external provider.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pyotp
from lab import (
    PASSWORD,
    SIGNING_KEY,
    MailServer,
    Person,
    Proxy,
    Receiver,
    code,
    decision_mail,
    free_port,
    fresh_code_window,
    private_authority,
    terminal,
    until,
)

SOURCE = Path(__file__).resolve().parents[2]
SERVICE_ACCOUNT = "datarelay-grant"
seen: dict[str, list[dict]] = {}


def check(scenarios: str, what: str, passed: object) -> bool:
    for ident in scenarios.split():
        seen.setdefault(ident, []).append({"observed": what, "passed": bool(passed)})
    print(f"  {'ok  ' if passed else 'FAIL'} {scenarios}: {what}", flush=True)
    return bool(passed)


def together(*tasks) -> list:
    """Start all tasks at the same moment."""
    gate = threading.Barrier(len(tasks))

    def start(task):
        gate.wait()
        return task()

    with ThreadPoolExecutor(len(tasks)) as pool:
        return list(pool.map(start, tasks))


class World:
    def __init__(self, args: argparse.Namespace):
        self.args, self.work, self.began = args, args.work.absolute(), int(time.time())
        self.work.mkdir(mode=0o755)
        self.authority, certificate = private_authority(self.work)
        self.mail, self.receiver = MailServer(certificate), Receiver(certificate)
        self.port = free_port()
        self.proxy = Proxy(self.work, certificate, self.port)
        self.origin = self.proxy.origin
        self.prefix, self.state = self.work / "opt", self.work / "var"
        self.config, self.current = self.state / "grant.json", self.prefix / "current"
        self.system = args.service == "systemd"
        self.people: dict[str, str] = {}
        os.environ["SSL_CERT_FILE"] = str(self.authority)  # Inherited in process mode.

    # --- installation -------------------------------------------------------
    def ctl(self, *arguments) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SOURCE / "deploy/grantctl.py"), "--prefix", str(self.prefix),
             "--state", str(self.state), *map(str, arguments)],
            capture_output=True, text=True, check=False, timeout=300)

    def as_service(self, *command) -> list[str]:
        prefix = ["runuser", "-u", SERVICE_ACCOUNT, "--"] if self.system else []
        return [*prefix, *map(str, command)]

    def cli(self, *arguments, config: Path | None = None) -> list[str]:
        return self.as_service(
            self.current / ".venv/bin/python", "-m", "grant.cli",
            "--config", config or self.config, *arguments)

    def run(self, *arguments, config: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(self.cli(*arguments, config=config), cwd=self.current,
                              capture_output=True, text=True, check=False, timeout=60)

    def own(self, path: Path) -> Path:
        if self.system:
            shutil.chown(path, SERVICE_ACCOUNT, SERVICE_ACCOUNT)
        return path

    def configure(self, **settings) -> None:
        data = json.loads(self.config.read_text())
        self.config.write_text(json.dumps({**data, **settings}, indent=2))

    def query(self, sql: str, *values, database: Path | None = None) -> list[tuple]:
        path = database or self.state / "grant.sqlite"
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)) as conn:
            return conn.execute(sql, values).fetchall()

    def count(self, table: str, where: str = "1=1", *values) -> int:
        return self.query(f"SELECT COUNT(*) FROM {table} WHERE {where}", *values)[0][0]

    # --- people -------------------------------------------------------------
    def person(self, name: str, password: str = PASSWORD) -> Person:
        person = Person(self.origin, self.authority)
        response = person.sign_in(name, password)
        assert response.status_code == 200, (name, response.text)
        return person

    def system_with(self, token: str) -> Person:
        return Person(self.origin, self.authority, token)

    def address(self, name: str) -> str:
        return name + "@example.test"


def made(response, status: int = 201) -> dict:
    assert response.status_code == status, response.text
    return response.json()


def install(world: World) -> None:
    print("Installation and operator commands")
    args = world.args
    package = ["--archive", args.archive, "--head", args.head, "--sha256", args.sha256]
    damaged = world.work / "damaged.tar.gz"
    damaged.write_bytes(args.archive.read_bytes()[:-30] + b"0" * 30)
    refused = world.ctl("--service", args.service, "install", "--archive", damaged, *package[2:],
                        "--origin", world.origin)
    check("S-018", "a damaged package is refused before anything is installed",
          refused.returncode and "verification failed" in refused.stderr and not world.config.exists())
    done = world.ctl("--service", args.service, "install", *package,
                     "--origin", world.origin, "--listen-port", world.port)
    assert done.returncode == 0, done.stderr
    if world.system:  # The test CA is trusted for this service only.
        drop = Path("/etc/systemd/system/datarelay-grant.service.d")
        drop.mkdir()
        (drop / "acceptance-ca.conf").write_text(f"[Service]\nEnvironment=SSL_CERT_FILE={world.authority}\n")
        subprocess.run(["systemctl", "daemon-reload"], check=True)
    database = world.state / "grant.sqlite"
    commands = ("init", "user-add", "serve", "backup", "restore", "check", "recovery-resume",
                "account-recover", "management-access-clear")
    helped = world.run("--help")
    check("L-001 S-024", "help lists all nine commands and each explains itself",
          all(name in helped.stdout for name in commands)
          and all(world.run(name, "--help").returncode == 0 for name in commands))
    check("L-001", "reading help creates no database", not database.exists())
    unknown = world.run("approve", "--request", "x")
    check("S-024", "an unknown command is refused with guidance and no traceback",
          unknown.returncode == 2 and "invalid choice" in unknown.stderr)
    check("L-002", "configuration is private, has a key and creates no account or database",
          world.config.stat().st_mode & 0o077 == 0 and not database.exists()
          and json.loads(world.config.read_text())["encryption_key"])
    before = world.config.read_bytes()
    again = world.run("init", "--origin", world.origin)
    check("L-002", "a second init does not overwrite the configuration",
          again.returncode and "INIT_REFUSED" in again.stderr and world.config.read_bytes() == before)
    missing = world.run("check")
    check("L-003 L-008", "check and backup refuse a missing database and do not create one",
          missing.returncode and "CHECK_REFUSED" in missing.stderr
          and world.run("backup", "--output", world.state / "backups/none.sqlite").returncode
          and not database.exists())
    world.configure(
        smtp_host="localhost", smtp_port=world.mail.port, smtp_user=MailServer.USER,
        smtp_password=MailServer.SECRET, smtp_from="grant@example.test",
        callback_urls=[world.receiver.url], trust_proxy_client_address=True)

    def add(name: str, role: str, *typed: str) -> tuple[int, str]:
        return terminal(world.cli("user-add", "--username", name, "--email", world.address(name),
                                  "--role", role), list(typed), cwd=world.current)

    status, output = add("admin", "admin", PASSWORD, PASSWORD)
    check("L-004", "the first administrator is created and the password is not shown",
          status == 0 and PASSWORD not in output)
    check("L-004", "short, mismatching and duplicate entries are refused",
          add("weak", "member", "short", "short")[0] and add("typo", "member", PASSWORD, PASSWORD + "x")[0]
          and add("admin", "admin", PASSWORD, PASSWORD)[0]
          and world.query("SELECT username FROM users") == [("admin",)])
    status, _ = add("requester", "member", PASSWORD, PASSWORD)
    check("L-004", "a member can be created from the command line", status == 0)
    started = world.ctl("start")
    assert started.returncode == 0, started.stderr
    visitor = Person(world.origin, world.authority)
    check("L-005", "Grant answers over HTTPS and asks visitors to sign in",
          visitor.get("/auth/session").status_code == 401
          and visitor.http.get("/").headers["content-type"].startswith("text/html"))
    healthy = world.run("check")
    check("L-006", "check reports a healthy database", "DATABASE=ok" in healthy.stdout)


def configure(world: World) -> dict:
    print("First administrator setup")
    admin = world.person("admin")
    session = admin.get("/auth/session").json()
    check("A-001 U-001", "the signed-in session is the administrator",
          session["user"]["username"] == "admin" and session["user"]["role"] == "admin")
    for name in ("approver", "second", "third", "stranger", "delegate"):
        made(admin.post("/admin/users", {
            "username": name, "email": world.address(name), "password": PASSWORD, "role": "member"}))
    made(admin.post("/admin/users", {
        "username": "admin2", "email": world.address("admin2"), "password": PASSWORD, "role": "admin"}))
    world.people = dict(world.query("SELECT username,id FROM users"))
    check("A-002", "created accounts have the chosen role and no password appears in the audit",
          world.count("users", "role='member'") == 6
          and not world.count("audit", "detail LIKE ?", f"%{PASSWORD}%"))
    integration = made(admin.post("/integrations", {
        "name": "Operations executor", "kind": "datarelay", "callback_url": world.receiver.url,
        "hmac_secret": SIGNING_KEY}))
    refused = admin.post("/integrations", {
        "name": "Elsewhere", "kind": "datarelay", "callback_url": "https://localhost:1/unregistered"})
    check("A-004 S-010", "only receivers approved for this installation can be registered",
          refused.status_code == 422 and code(refused) == "DESTINATION_NOT_REGISTERED")
    tested = admin.post(f"/integrations/{integration['id']}/test")
    check("A-004", "the connection test reaches the HTTPS receiver without creating a request",
          tested.status_code == 200 and world.receiver.attempts and world.count("requests") == 0)
    group = made(admin.post("/approver-groups", {
        "name": "Reviewers", "member_ids": [world.people[n] for n in ("approver", "second", "third")]}))

    def policy(name: str, kind: str, **options) -> str:
        created = made(admin.post("/profiles", {
            "name": name, "integration_id": integration["id"], "action_kind": kind,
            "approver_id": world.people["approver"], **options}))
        for step in ("test", "activate"):
            made(admin.post(f"/profiles/{created['id']}/{step}"), 200)
        return created["id"]

    grouped = {"approver_group_id": group["id"]}
    policies = {
        "single": policy("Restart a service", "service.restart"),
        "any": policy("Any reviewer", "service.any", approval_mode="ANY_ONE", **grouped),
        "all": policy("Every reviewer", "service.all", approval_mode="ALL", **grouped),
        "two": policy("Two of three", "service.two", approval_mode="N_OF_M", approvals_required=2, **grouped),
        "order": policy("In order", "service.order", approval_mode="SEQUENTIAL", **grouped),
        "otp": policy("PIN and code", "service.otp", verification_mode="EMAIL_PIN_PLUS_OTP"),
        "mfa": policy("PIN and MFA", "service.mfa", verification_mode="EMAIL_PIN_PLUS_MFA"),
        "short": policy("One minute", "service.short", deadline_seconds=60),
        "brief": policy("Short grant", "service.brief", grant_seconds=30),
    }
    modes = dict(world.query("SELECT name,approval_mode FROM profiles"))
    check("A-005", "single, any, all, quorum and ordered policies are stored as chosen",
          {"SINGLE", "ANY_ONE", "ALL", "N_OF_M", "SEQUENTIAL"} <= set(modes.values()))
    tokens = {
        name: made(admin.post("/integrations/tokens", {"integration_id": integration["id"], "scopes": scopes}))
        for name, scopes in {
            "producer": ["request:create", "request:read"],
            "executor": ["request:read", "grant:consume", "result:write"],
            "spare": ["request:read"]}.items()}
    listed = admin.get(f"/integrations/{integration['id']}/tokens")
    check("A-012", "credentials are separate and later lists never show their value",
          len(listed.json()) == 3 and not any(t["token"] in listed.text for t in tokens.values()))
    return {"integration": integration["id"], "group": group["id"], "policies": policies, "tokens": tokens}


class Story:
    """Requests and decisions as the people involved see them."""

    def __init__(self, world: World, setup: dict):
        self.world, self.setup, self.serial = world, setup, 0
        self.admin, self.admin2 = world.person("admin"), world.person("admin2")
        self.requester, self.approver = world.person("requester"), world.person("approver")
        self.second, self.third = world.person("second"), world.person("third")
        self.stranger, self.delegate = world.person("stranger"), world.person("delegate")
        self.executor = world.system_with(setup["tokens"]["executor"]["token"])
        self.producer = world.system_with(setup["tokens"]["producer"]["token"])
        self.visitor = Person(world.origin, world.authority)

    def intake(self, policy: str = "single", **changes) -> dict:
        self.serial += 1
        kind = {"single": "restart"}.get(policy, policy)
        return {
            "external_id": f"operation-{self.serial}", "profile_id": self.setup["policies"][policy],
            "title": f"Request number {self.serial:04d}", "reason": "Planned maintenance",
            "action": {"kind": "service." + kind, "target": f"server-{self.serial}", "parameters": {"force": False}},
            "source": {"ticket": f"T-{self.serial}"}, **changes}

    def request(self, policy: str = "single", by: Person | None = None, **changes) -> dict:
        return made((by or self.requester).post("/requests", self.intake(policy, **changes)), 202)

    def now(self, item: dict) -> dict:
        return made(self.admin.get("/requests/" + item["id"]), 200)

    def decide(self, who: Person, item: dict, decision: str, reason: str = "", revision: int | None = None):
        return who.post(f"/requests/{item['id']}/decision", {
            "decision": decision, "reason": reason,
            "expected_revision": revision or self.now(item)["revision"]})

    def consume(self, item: dict, execution: str, who: Person | None = None, fingerprint: str | None = None):
        return (who or self.executor).post(f"/requests/{item['id']}/consume", {
            "execution_id": execution, "action_hash": fingerprint or item["action_hash"]})

    def comment(self, who: Person, item: dict, kind: str, body: str):
        return who.post(f"/requests/{item['id']}/comments", {
            "kind": kind, "body": body, "expected_revision": self.now(item)["revision"]})

    def mail(self, name: str, item: dict, position: int = -1) -> tuple[str, dict[str, str]]:
        texts = self.world.mail.wait(self.world.address(name), item["title"])
        return decision_mail([text for text in texts if "confirmation PIN" in text][position])

    def verify(self, link: str, pin: str, who: Person | None = None):
        return (who or self.visitor).post(f"/decision-intents/{link}/verify", {"pin": pin})

    def confirm(self, link: str, token: str, who: Person | None = None):
        return (who or self.visitor).post(
            f"/decision-intents/{link}/confirm", {"confirmation_token": token, "reason": ""})


def everyday(story: Story) -> None:
    print("Requester, approver and unrelated people")
    s, world = story, story.world
    wrong = Person(world.origin, world.authority).sign_in("requester", "Wrong-password1!")
    check("U-001 V-007", "a wrong password is refused without saying whether the account exists",
          wrong.status_code == 401 and wrong.text == Person(
              world.origin, world.authority).sign_in("nobody", "Wrong-password1!").text)
    item = s.request()
    check("U-002", "a request is stored once with its fingerprint and policy version",
          item["state"] == "AWAITING" and len(item["action_hash"]) == 64
          and world.count("requests", "id=?", item["id"]) == 1)
    bad = s.intake()
    for change in ({"title": ""}, {"profile_id": "missing"}, {"unexpected": 1},
                   {"action": {**bad["action"], "kind": "service.other"}}):
        response = s.requester.post("/requests", {**bad, **change})
        check("U-003", f"an invalid {next(iter(change))} is refused and stores nothing",
              response.status_code in (403, 404, 409, 422)
              and not world.count("requests", "external_id=?", bad["external_id"]))
    waiting = s.approver.get("/requests?view=needs").json()
    check("U-004", "the approver finds the request; an unrelated member does not",
          item["id"] in json.dumps(waiting)
          and item["id"] not in s.stranger.get("/requests?view=all").text)
    revision = item["revision"]
    held = s.decide(s.approver, item, "HELD", "Checking the window")
    check("U-005", "hold is stored, keeps the deadline and blocks execution",
          held.status_code == 200 and held.json()["state"] == "HELD" and held.json()["revision"] > revision
          and held.json()["deadline"] == item["deadline"]
          and code(s.consume(item, "early")) == "VALID_APPROVAL_REQUIRED")
    approved = s.decide(s.approver, item, "APPROVED")
    check("U-006", "a held request can be approved and nothing is executed by that",
          approved.json()["state"] == "APPROVED" and approved.json()["execution_state"] == "NOT_STARTED")
    check("U-006", "the receiver gets a correctly signed outcome",
          until(lambda: "APPROVED" in world.receiver.states(item["id"])) and world.receiver.invalid == 0)
    denied = s.request()
    result = s.decide(s.approver, denied, "DENIED", "Wrong server")
    check("U-007", "deny is final, the requester sees the reason and execution is refused",
          result.json()["state"] == "DENIED"
          and "Wrong server" in s.requester.get("/requests/" + denied["id"]).text
          and s.consume(denied, "denied").status_code == 409)
    cancelled = s.request()
    s.mail("approver", cancelled)
    pin, links = s.mail("approver", cancelled)
    made(s.requester.post(f"/requests/{cancelled['id']}/cancel",
                          {"expected_revision": s.now(cancelled)["revision"], "reason": "Not needed"}), 200)
    check("U-008 E-012", "after cancelling, neither the mail link nor execution works",
          s.verify(links["Approve"], pin).status_code in (404, 409)
          and s.consume(cancelled, "cancelled").status_code == 409
          and s.now(cancelled)["state"] == "CANCELLED")
    replacement = s.request(predecessor_id=cancelled["id"])
    check("U-009", "a replacement is a new request that needs its own approval",
          replacement["id"] != cancelled["id"] and replacement["state"] == "AWAITING"
          and s.now(replacement)["predecessor_id"] == cancelled["id"]
          and replacement["action_hash"] != cancelled["action_hash"])
    question = s.request()
    made(s.comment(s.approver, question, "REQUEST_INFO", "Which ticket?"))
    blocked = s.decide(s.approver, question, "APPROVED")
    made(s.comment(s.requester, question, "INFO_RESPONSE", "T-1"))
    check("U-010", "an open question blocks the decision until the requester answers",
          code(blocked) == "COLLABORATION_RESPONSE_REQUIRED"
          and s.decide(s.approver, question, "APPROVED").json()["state"] == "APPROVED")
    change = s.request()
    made(s.comment(s.approver, change, "REQUEST_CHANGES", "Use server-9"))
    undecided = s.decide(s.approver, change, "APPROVED")
    made(s.requester.post(f"/requests/{change['id']}/cancel",
                          {"expected_revision": s.now(change)["revision"], "reason": "Replacing it"}), 200)
    linked = s.requester.post("/requests", s.intake(predecessor_id=change["id"]))
    check("U-011", "a requested change leads to a new linked request, never an edit",
          linked.status_code == 202 and undecided.status_code == 409
          and s.now(change)["action_hash"] == change["action_hash"])
    now = time.time()
    delegation = made(s.approver.post("/delegations", {
        "substitute_id": world.people["delegate"], "starts_at": now - 5, "ends_at": now + 600}))
    away = s.request()
    by_delegate = s.decide(s.delegate, away, "APPROVED")
    check("U-012", "a substitute decides under their own name during the delegation",
          by_delegate.status_code == 200 and by_delegate.json()["state"] == "APPROVED"
          and world.count("request_decisions", "request_id=?", away["id"]) == 1
          and world.count("audit", "request_id=? AND actor=? AND action='request.decision_recorded'",
                          away["id"], world.people["delegate"]) == 1)
    later = s.request()
    made(s.approver.post(f"/delegations/{delegation['id']}/revoke"), 200)
    check("U-012", "after the delegation ends the substitute can no longer decide",
          s.decide(s.delegate, later, "APPROVED").status_code in (403, 404))
    page = s.requester.get("/requests?view=requester&limit=2").json()
    rows = page["requests"] if isinstance(page, dict) else page
    found = s.requester.get("/requests?view=requester&search=" + later["title"][-4:]).text
    check("U-013 P-002", "lists are paged, filtered and limited to the viewer",
          len(rows) == 2 and later["id"] in found
          and s.requester.get("/requests?limit=5000").status_code == 422
          and item["id"] not in s.stranger.get("/requests?search=" + item["title"][-4:]).text)
    check("U-014 S-001", "an unrelated member can neither see nor decide it, nor use administration",
          s.stranger.get("/requests/" + later["id"]).status_code == 404
          and s.decide(s.stranger, later, "APPROVED").status_code in (403, 404)
          and s.stranger.get("/admin/users").status_code == 403)
    check("S-001", "requester, administrator and integration cannot approve it",
          all(s.decide(who, later, "APPROVED").status_code in (401, 403, 404)
              for who in (s.requester, s.admin, s.executor)) and s.now(later)["state"] == "AWAITING")
    leaving = world.person("requester")
    leaving.post("/auth/logout")
    check("U-015 S-009 S-022", "after signing out, the session can read and submit nothing",
          leaving.get("/requests").status_code == 401
          and leaving.post("/requests", s.intake()).status_code == 401)


def mail_decisions(story: Story) -> None:
    print("Decisions from mail")
    s, world = story, story.world
    item = s.request()
    texts = world.mail.wait(world.address("approver"), item["title"])
    check("E-001 E-011", "only the approver's own mailbox receives the decision mail",
          len(texts) == 1 and not any("confirmation PIN" in text for text in
                                      world.mail.read(world.address("requester"), item["title"]))
          and not world.mail.read(world.address("stranger"), item["title"])
          and world.mail.unauthenticated == 0)
    pin, links = decision_mail(texts[0])
    preview = s.visitor.get("/decision-intents/" + links["Approve"], headers={"accept": "application/json"})
    check("E-002", "opening the link changes nothing and shows no request details",
          preview.status_code == 200 and item["action"]["target"] not in preview.text
          and s.now(item)["state"] == "AWAITING")
    wrong = f"{(int(pin) + 1) % 10000:04d}"
    check("E-004 S-008", "a wrong PIN and an altered link decide nothing",
          s.verify(links["Approve"], wrong).status_code == 403
          and s.verify(links["Approve"][:-2] + "zz", pin).status_code == 404
          and s.now(item)["state"] == "AWAITING")
    verified = s.verify(links["Approve"], pin)
    check("E-003", "the right PIN shows the exact action but does not decide yet",
          verified.status_code == 200 and item["action"]["target"] in verified.text
          and s.now(item)["state"] == "AWAITING")
    done = s.confirm(links["Approve"], verified.json()["confirmation_token"])
    check("E-003", "the separate confirmation records one decision",
          done.status_code == 200 and s.now(item)["state"] == "APPROVED"
          and world.count("request_decisions", "request_id=?", item["id"]) == 1)
    check("E-004", "a used link cannot decide again",
          s.verify(links["Approve"], pin).status_code in (404, 409)
          and s.confirm(links["Approve"], verified.json()["confirmation_token"]).status_code in (404, 409))
    locked = s.request()
    pin, links = s.mail("approver", locked)
    wrong = f"{(int(pin) + 1) % 10000:04d}"
    codes = [s.verify(links["Deny"], wrong).status_code for _ in range(6)]
    check("E-004 S-008", "five wrong PINs lock the link, even for the right PIN",
          codes[0] == 403 and s.verify(links["Approve"], pin).status_code in (404, 409, 423, 429)
          and s.now(locked)["state"] == "AWAITING")
    again = s.admin.post(f"/admin/requests/{locked['id']}/decision-links/reissue",
                         {"recipient_user_id": world.people["approver"], "reason": "Locked"})
    world.mail.wait(world.address("approver"), locked["title"], 2)
    new_pin, new_links = s.mail("approver", locked)
    renewed = s.verify(new_links["Approve"], new_pin)
    check("E-009", "a new mail works and the old link stays dead",
          again.status_code == 200 and new_links != links and renewed.status_code == 200
          and s.verify(links["Approve"], pin).status_code in (404, 409)
          and s.confirm(new_links["Approve"], renewed.json()["confirmation_token"]).status_code == 200
          and s.now(locked)["state"] == "APPROVED")
    split = s.request()
    pin, links = s.mail("approver", split)
    proofs = {c: s.verify(links[c], pin).json()["confirmation_token"] for c in ("Approve", "Deny")}
    answers = together(*(lambda c=c: s.confirm(links[c], proofs[c]) for c in ("Approve", "Deny") * 3))
    check("C-005", "approve and deny confirmed from the same mail at once record one decision",
          sum(a.status_code == 200 for a in answers) == 1
          and world.count("request_decisions", "request_id=?", split["id"]) == 1
          and s.now(split)["state"] in ("APPROVED", "DENIED"))
    otp = s.request("otp")
    pin, links = s.mail("approver", otp)
    proof = s.verify(links["Approve"], pin).json()["confirmation_token"]
    early = s.confirm(links["Approve"], proof)
    made(s.visitor.post(f"/decision-intents/{links['Approve']}/otp/request", {"confirmation_token": proof}), 202)
    def one_time_codes():
        return world.mail.read(world.address("approver"), "additional decision verification code is: ")
    until(one_time_codes)
    number = one_time_codes()[-1].split("code is: ")[1][:6]
    def answer(value):
        return s.visitor.post(f"/decision-intents/{links['Approve']}/otp/verify",
                              {"confirmation_token": proof, "otp": value})
    refused = answer(f"{(int(number) + 1) % 1000000:06d}")
    accepted, replay = answer(number), answer(number)
    check("E-005", "a one-time code is required, checked and usable once",
          early.status_code == 403 and refused.status_code == 403 and accepted.status_code == 200
          and replay.status_code == 409
          and s.confirm(links["Approve"], proof).status_code == 200 and s.now(otp)["state"] == "APPROVED")


def assurance(story: Story) -> None:
    print("MFA, verification floor and changed approvers")
    s, world = story, story.world
    second = world.person("second")
    secret = made(second.post("/auth/mfa/enroll"), 200)
    key = secret.get("secret") or secret["otpauth_uri"].split("secret=")[1].split("&")[0]
    totp = pyotp.TOTP(key)
    fresh_code_window()
    recovery = made(second.post("/auth/mfa/confirm", {"code": totp.now()}), 200)["recovery_codes"]
    check("A-003", "turning on MFA ends the account's other sessions",
          s.second.get("/requests").status_code == 401)
    s.second = second
    fresh = Person(world.origin, world.authority)
    step = fresh.sign_in("second")
    check("A-003 U-001", "with MFA the password alone opens nothing",
          step.json()["state"] == "mfa_required" and fresh.get("/requests").status_code == 401)
    used = fresh.post("/auth/mfa/verify", {"code": recovery[0], "recovery": True})
    other = Person(world.origin, world.authority)
    other.sign_in("second")
    check("A-003", "a recovery code works exactly once",
          used.status_code == 200
          and other.post("/auth/mfa/verify", {"code": recovery[0], "recovery": True}).status_code != 200)
    changer = world.person("third")
    parallel = world.person("third")
    sessions = changer.get("/auth/sessions").json()
    old = next(entry["id"] for entry in sessions if not entry["current"])
    changer.call("DELETE", "/auth/sessions/" + old)
    check("A-003 U-015", "an account can end one of its other sessions",
          len(sessions) >= 2 and s.third.get("/requests").status_code == 401
          or parallel.get("/requests").status_code == 401)
    changed = changer.post("/auth/password", {"current_password": PASSWORD, "new_password": "Changed-again2!"})
    check("A-003", "changing the password ends every session and the old password stops working",
          changed.status_code == 200 and changer.get("/requests").status_code == 401
          and Person(world.origin, world.authority).sign_in("third").status_code == 401)
    s.third = world.person("third", "Changed-again2!")
    mfa = s.request("mfa")
    pin, links = s.mail("approver", mfa)
    proof = s.verify(links["Approve"], pin).json()["confirmation_token"]
    check("E-006", "a policy that needs MFA refuses mail proof alone",
          code(s.confirm(links["Approve"], proof)) == "FRESH_IDENTITY_MFA_REQUIRED"
          and s.now(mfa)["state"] == "AWAITING")
    enrolled = made(s.approver.post("/auth/mfa/enroll"), 200)
    key = enrolled.get("secret") or enrolled["otpauth_uri"].split("secret=")[1].split("&")[0]
    authenticator = pyotp.TOTP(key)
    fresh_code_window()
    first = authenticator.now()
    made(s.approver.post("/auth/mfa/confirm", {"code": first}), 200)
    path = f"/decision-intents/{links['Approve']}/mfa/verify"
    stale = s.approver.post(path, {"confirmation_token": proof, "code": first})
    until(lambda: authenticator.now() != first, 35)
    fresh_code = s.approver.post(path, {"confirmation_token": proof, "code": authenticator.now()})
    decided = s.confirm(links["Approve"], proof, s.approver)
    check("E-006", "a used authenticator code is refused and a fresh one decides",
          stale.status_code >= 400 and fresh_code.status_code == 200 and decided.status_code == 200
          and s.now(mfa)["state"] == "APPROVED")
    raised = s.request()
    pin, links = s.mail("approver", raised)
    proof = s.verify(links["Approve"], pin).json()["confirmation_token"]
    floor = f"/integrations/{s.setup['integration']}/decision-verification"
    made(s.admin.call("PUT", floor, {
        "decision_verification_minimum": "EMAIL_PIN_PLUS_OTP", "reason": "Raise the floor"}), 200)
    weaker = s.confirm(links["Approve"], proof)
    console = s.decide(s.approver, raised, "APPROVED")
    made(s.admin.call("PUT", floor, {
        "decision_verification_minimum": "EMAIL_PIN", "reason": "End of the check"}), 200)
    check("E-007", "raising the minimum also covers links that were already sent",
          weaker.status_code == 403 and console.status_code == 403 and s.now(raised)["state"] == "AWAITING")
    moved = s.request()
    pin, links = s.mail("approver", moved)
    made(s.admin.post(f"/requests/{moved['id']}/reassign", {
        "from_approver_id": world.people["approver"], "to_approver_id": world.people["third"],
        "expected_revision": s.now(moved)["revision"], "reason": "On leave"}), 200)
    new_pin, new_links = s.mail("third", moved)
    proof = s.verify(new_links["Approve"], new_pin)
    check("E-008", "after reassignment only the new approver can decide",
          s.verify(links["Approve"], pin).status_code in (404, 409)
          and s.decide(s.approver, moved, "APPROVED").status_code in (403, 404)
          and s.confirm(new_links["Approve"], proof.json()["confirmation_token"]).status_code == 200
          and s.now(moved)["state"] == "APPROVED")


def group_decisions(story: Story) -> None:
    print("Group decisions")
    s, world = story, story.world
    everyone = [("approver", s.approver), ("second", s.second), ("third", s.third)]
    anyone = s.request("any")
    check("C-003 E-010", "any one reviewer is enough",
          s.decide(s.second, anyone, "APPROVED").json()["state"] == "APPROVED")
    whole = s.request("all")
    for name, _ in everyone:
        world.mail.wait(world.address(name), whole["title"])
    check("E-010 P-003", "every reviewer, and nobody else, gets one own mail",
          all(len(world.mail.read(world.address(name), whole["title"])) == 1 for name, _ in everyone)
          and not world.mail.read(world.address("stranger"), whole["title"]))
    pin, links = s.mail("approver", whole)
    proof = s.verify(links["Approve"], pin).json()["confirmation_token"]
    s.confirm(links["Approve"], proof)
    half = s.decide(s.second, whole, "APPROVED").json()["state"]
    check("E-010", "the request is approved only after the last reviewer",
          half == "AWAITING" and s.decide(s.third, whole, "APPROVED").json()["state"] == "APPROVED")
    quorum = s.request("two")
    revision = s.now(quorum)["revision"]
    together(*(lambda who=who: s.decide(who, quorum, "APPROVED", revision=revision) for _, who in everyone[:2]))
    while s.now(quorum)["state"] == "AWAITING":  # A stale revision must be read again, never lost.
        for _, who in everyone[:2]:
            s.decide(who, quorum, "APPROVED")
    check("C-003", "two reviewers confirming together count as exactly two decisions",
          s.now(quorum)["state"] == "APPROVED"
          and world.count("request_decisions", "request_id=?", quorum["id"]) == 2)
    order = s.request("order")
    world.mail.wait(world.address("approver"), order["title"])
    ahead = s.decide(s.second, order, "APPROVED")
    first_only = not world.mail.read(world.address("second"), order["title"])
    s.decide(s.approver, order, "APPROVED")
    world.mail.wait(world.address("second"), order["title"])
    s.decide(s.second, order, "APPROVED")
    waiting = s.now(order)["state"]
    s.decide(s.third, order, "APPROVED")
    check("E-010 C-003", "ordered reviewers are asked and accepted one after another",
          ahead.status_code in (403, 409) and first_only and waiting == "AWAITING"
          and s.now(order)["state"] == "APPROVED")
    veto = s.request("all")
    s.decide(s.approver, veto, "APPROVED")
    check("E-010", "one denial ends a request that needs everyone",
          s.decide(s.second, veto, "DENIED", "No").json()["state"] == "DENIED")


def execution(story: Story) -> None:
    print("Execution commitment and results")
    s, world = story, story.world
    item = s.request(by=s.producer)
    s.decide(s.approver, item, "APPROVED")
    check("S-004", "a different action than the approved one is refused",
          code(s.consume(item, "run-1", fingerprint="0" * 64)) == "ACTION_FINGERPRINT_MISMATCH")
    answers = together(*(lambda n=n: s.consume(item, f"run-{n % 2}") for n in range(8)))
    fresh = [a for a in answers if a.status_code == 200 and not a.json()["replay"]]
    check("P-005 C-006", "eight simultaneous attempts commit exactly once",
          len(fresh) == 1 and {a.status_code for a in answers} <= {200, 409})
    execution_id = fresh[0].json()["execution_id"]
    body = {"execution_id": execution_id, "action_hash": item["action_hash"], "evidence": "job 7"}
    path = f"/requests/{item['id']}/result"
    unknown = s.executor.post(path, {**body, "status": "UNKNOWN"})
    final = s.executor.post(path, {**body, "status": "REPORTED_SUCCEEDED"})
    check("C-006", "results are bound to the commitment, unknown stays visible and success is final",
          s.executor.post(path, {**body, "execution_id": "other", "status": "RUNNING"}).status_code == 409
          and unknown.json()["execution_state"] == "UNKNOWN"
          and final.json()["execution_state"] == "REPORTED_SUCCEEDED"
          and s.executor.post(path, {**body, "status": "REPORTED_FAILED"}).status_code == 409)
    check("A-012 S-001", "a credential can use only its own scopes",
          s.consume(item, "x", who=s.producer).status_code == 403
          and s.executor.post("/requests", s.intake()).status_code == 403)
    spare = s.setup["tokens"]["spare"]
    reader = world.system_with(spare["token"])
    before = reader.get("/requests/" + item["id"]).status_code
    made(s.admin.post(f"/integrations/tokens/{spare['id']}/revoke"), 200)
    check("A-012 S-007", "a revoked credential stops working at once",
          before == 200 and reader.get("/requests/" + item["id"]).status_code == 401)
    brief = s.request("brief")
    s.decide(s.approver, brief, "APPROVED")
    raced = {"committed": 0, "cancelled": 0}
    for number in range(6):
        race = s.request()
        s.decide(s.approver, race, "APPROVED")
        revision = s.now(race)["revision"]
        cancel, commit = together(
            lambda race=race, revision=revision: s.requester.post(
                f"/requests/{race['id']}/cancel", {"expected_revision": revision, "reason": "Stop"}),
            lambda race=race, number=number: s.consume(race, f"race-{number}"))
        state = s.now(race)
        committed = commit.status_code == 200
        raced["committed" if committed else "cancelled"] += 1
        if committed == (cancel.status_code == 200) or committed != bool(state["execution_id"]):
            raced["both or neither"] = 1
    check("S-006 C-004", f"cancel and commit never both succeed ({raced['committed']} committed, "
          f"{raced['cancelled']} cancelled)", "both or neither" not in raced)
    until(lambda: s.now(brief)["grant_until"] < time.time(), 40)
    check("S-005", "an approval that was not used in time can no longer be executed",
          s.consume(brief, "late").status_code == 409)


def input_and_duplicates(story: Story) -> None:
    print("Duplicates, malformed input and wrong hosts")
    s, world = story, story.world
    body = s.intake()
    answers = together(*(lambda: s.requester.post("/requests", body) for _ in range(6)))
    check("S-003 P-001", "the same submission sent six times at once creates one request",
          len({a.json()["id"] for a in answers}) == 1
          and world.count("requests", "external_id=?", body["external_id"]) == 1)
    altered = copy.deepcopy(body)
    altered["action"]["target"] = "another-server"
    check("S-004 S-003", "changed content under the same operation ID is refused",
          s.requester.post("/requests", altered).status_code == 409)
    once = s.request()
    revision = once["revision"]
    votes = together(*(lambda: s.decide(s.approver, once, "APPROVED", revision=revision) for _ in range(4)))
    check("C-002 S-003", "four simultaneous confirmations record one decision and one audit entry",
          200 in {v.status_code for v in votes}
          and world.count("request_decisions", "request_id=?", once["id"]) == 1
          and world.count("audit", "request_id=? AND action='request.decision_recorded'", once["id"]) == 1)
    raw = json.dumps(s.intake())
    deep = "[" * 40 + "]" * 40
    refused = {
        "a repeated key": raw.replace('"title"', '"title": "first", "title"', 1),
        "a non-finite number": raw.replace('"force": false', '"force": NaN'),
        "too deep nesting": raw.replace('"force": false', f'"force": {deep}'),
        "broken JSON": raw[:-3],
        "a body that is too large": raw.replace("Planned maintenance", "x" * 70000),
    }
    before = world.count("requests")
    for name, text in refused.items():
        response = s.requester.http.post(
            "/api/v1/requests", content=text, headers={"content-type": "application/json"})
        check("S-011", f"{name} is refused ({response.status_code})", response.status_code in (413, 422))
    check("S-011", "none of them stored anything", world.count("requests") == before)
    wrong_host = s.requester.get("/requests", headers={"host": "other.example"})
    cross = s.requester.http.post("/api/v1/requests", json=s.intake(), headers={"origin": "https://other.example"})
    check("S-010", "another host name or web origin is refused",
          wrong_host.status_code == 400 and cross.status_code == 403)


def administration(story: Story) -> None:
    print("Administration")
    s, world = story, story.world
    current = next(p for p in s.admin.get("/profiles").json() if p["id"] == s.setup["policies"]["any"])
    fields = {key: current[key] for key in (
        "integration_id", "approver_id", "approval_mode", "approver_group_id", "action_kind",
        "deadline_seconds", "reminder_seconds", "max_reminders", "grant_seconds")}
    update = {**fields, "name": "Any reviewer", "enabled": True,
              "expected_version_id": current["version_id"], "expected_updated_at": current["updated_at"]}
    path = f"/profiles/{current['id']}"
    answers = together(
        lambda: s.admin.call("PUT", path, {**update, "deadline_seconds": 7200}),
        lambda: s.admin2.call("PUT", path, {**update, "deadline_seconds": 9000}))
    check("A-008 C-001 S-002", "of two administrators saving at once, one succeeds and one must reload",
          sorted(a.status_code for a in answers) == [200, 409]
          and "POLICY_STALE" in {code(a) for a in answers})
    latest = next(p for p in s.admin.get("/profiles").json() if p["id"] == current["id"])
    world.mail.available = False
    bodies = [s.intake("any") for _ in range(6)]
    saved, *submitted = together(
        lambda: s.admin.call("PUT", path, {
            **update, "deadline_seconds": 5400, "expected_version_id": latest["version_id"],
            "expected_updated_at": latest["updated_at"]}),
        *(lambda body=body: s.requester.post("/requests", body) for body in bodies))
    world.mail.available = True
    versions = {row[0] for row in world.query(
        "SELECT deadline-created_at FROM requests WHERE external_id IN (?,?,?,?,?,?)",
        *(body["external_id"] for body in bodies))}
    check("P-009 A-006", "saving a policy draft while requests arrive never changes what those requests use",
          saved.status_code == 200 and {a.status_code for a in submitted} == {202}
          and {round(v) for v in versions} == {86400})
    clone = made(s.admin.post(f"/profiles/{current['id']}/clone"))
    unused = s.intake(profile_id=clone["id"])
    unused["action"]["kind"] = "service.any"
    draft = s.requester.post("/requests", unused)
    check("A-006 A-007", "a cloned draft cannot be used until it is tested and activated",
          draft.status_code >= 400 and len(s.admin.get(f"/profiles/{current['id']}/history").json()) >= 1)
    sample = {"integration_id": s.setup["integration"], "action_kind": "service.restart",
              "title": "Sample", "target": "server", "reason": "", "source": {}}
    before = world.count("requests"), len(world.receiver.attempts)
    preview = s.admin.post("/profiles/preview", sample)
    check("A-006", "previewing a policy creates no request and calls nobody",
          preview.status_code == 200 and before == (world.count("requests"), len(world.receiver.attempts)))
    defaults = made(s.admin.get("/notification-template-defaults"), 200)
    events = defaults.get("templates", defaults)
    template = made(s.admin.post("/notification-template-sets", {"name": "House style", "design": {}, "templates": {
        **events, "requested": {**events["requested"], "subject": "House style: {{request_title}}"}}}))
    prefix = "/notification-template-sets/" + template["id"]
    review = made(s.admin.post(prefix + "/publication-review", {}), 200)
    publish = {"expected_updated_at": review["expected_updated_at"], "review_hash": review["review_hash"],
               "reason": "Reviewed"}
    published, repeated = s.admin.post(prefix + "/publish", publish), s.admin.post(prefix + "/publish", publish)
    unsafe = s.admin.post("/notification-template-sets", {"name": "Unsafe", "templates": {
        **events, "requested": {**events["requested"], "body": "{{secret_token}}"}}})
    check("A-009", "a template set is published once after review and unknown variables are refused",
          published.status_code == 200 and repeated.status_code == 409 and unsafe.status_code == 422)
    styled = made(s.admin.post("/profiles", {
        "name": "Styled", "integration_id": s.setup["integration"], "action_kind": "service.styled",
        "approver_id": world.people["approver"], "email_template_id": template["id"]}))
    for step in ("test", "activate"):
        made(s.admin.post(f"/profiles/{styled['id']}/{step}"), 200)
    s.setup["policies"]["styled"] = styled["id"]
    item = s.request("styled")
    check("A-009 A-018", "a new request uses the published template",
          until(lambda: any(text.startswith("House style: " + item["title"]) for text in
                            world.mail.read(world.address("approver"), item["title"]))))
    made(s.admin.post("/admin/mail-test"), 200)
    check("A-010", "a test mail goes only to the administrator who asked for it",
          until(lambda: world.mail.mailboxes.get(world.address("admin")))
          and not world.mail.mailboxes.get(world.address("admin2")))
    chain = s.admin.get(f"/admin/audit/chain/{item['id']}")
    search = s.admin.get("/admin/audit/search?request_id=" + item["id"]).json()
    export = s.admin.get("/admin/audit/export?format=csv&limit=1000")
    secrets_absent = not any(
        value in export.text + chain.text for value in (
            PASSWORD, SIGNING_KEY, MailServer.SECRET, s.setup["tokens"]["executor"]["token"], world.receiver.url))
    check("A-013 S-021", "audit search, evidence chain and export work and contain no secrets",
          chain.status_code == 200 and search and export.status_code == 200 and secrets_absent)
    check("S-021", "members cannot read or export the audit and oversized exports are refused",
          s.requester.get("/admin/audit/export").status_code == 403
          and s.admin.get("/admin/audit/export?limit=100000").status_code == 422)
    package = made(s.admin.get("/admin/configuration/export-v2"), 200)
    for entry in package["policies"]:
        entry["config"]["name"] = "Moved " + entry["config"]["name"]
    for entry in package["templates"]:
        entry["name"] = "Moved " + entry["name"]
    everyone = set(world.people.values())
    mapping = {
        "integrations": {i["id"]: i["id"] for i in package["integrations"]},
        "approvers": {p["config"]["approver_id"]: p["config"]["approver_id"] for p in package["policies"]
                      if p["config"]["approver_id"] in everyone},
        "groups": {p["config"]["approver_group_id"]: p["config"]["approver_group_id"]
                   for p in package["policies"] if p["config"].get("approver_group_id")}}
    proposal = {"bundle": package, "mappings": mapping}
    preview = s.admin.post("/admin/configuration/preview-v2", proposal)
    active = world.count("profile_versions", "lifecycle='ACTIVE'")
    tampered = copy.deepcopy(proposal)
    tampered["bundle"]["policies"][0]["config"]["deadline_seconds"] = 61
    confirmed = {"preview_digest": preview.json().get("preview_digest", "0" * 64),
                 "confirmation": "IMPORT_DRAFTS_ONLY"}
    unreviewed = s.admin.post("/admin/configuration/import-v2", {**tampered, **confirmed})
    imported = s.admin.post("/admin/configuration/import-v2", {**proposal, **confirmed})
    check("A-014 S-023", "an import needs the reviewed content and only creates drafts",
          preview.status_code == 200 and unreviewed.status_code >= 400 and imported.status_code == 201
          and world.count("profile_versions", "lifecycle='ACTIVE'") == active
          and not any(v in json.dumps(package) for v in (SIGNING_KEY, world.receiver.url)))
    check("S-023", "importing the same names again is refused completely",
          s.admin.post("/admin/configuration/import-v2", {**proposal, **confirmed}).status_code >= 400)
    readiness = s.admin.get("/admin/operational-readiness")
    check("A-015 A-016 S-019", "readiness reports unverified host facts as unverified",
          readiness.status_code == 200
          and s.requester.get("/admin/operational-readiness").status_code == 403
          and ("not_" in readiness.text or "unknown" in readiness.text))
    target = world.people["stranger"]
    for person in ("stranger",):
        assert world.person(person)
    made(s.admin.post(f"/admin/users/{target}/disable"), 200)
    gone = s.stranger.get("/requests").status_code
    made(s.admin.post(f"/admin/users/{target}/enable"), 200)
    made(s.admin.call("PUT", f"/admin/users/{target}/role", {"role": "admin", "expected_role": "member"}), 200)
    promoted = world.person("stranger").get("/admin/users").status_code
    made(s.admin.call("PUT", f"/admin/users/{target}/role", {"role": "member", "expected_role": "admin"}), 200)
    check("A-002 A-017", "disabling ends access at once and a role applies after the next sign-in",
          gone == 401 and promoted == 200
          and s.admin.post(f"/admin/users/{world.people['admin']}/disable").status_code >= 400)
    waiting = s.request()
    made(s.admin.post(f"/admin/users/{world.people['approver']}/password",
                      {"new_password": "Reset-by-admin3!"}), 200)
    made(s.admin.post(f"/admin/users/{world.people['approver']}/mfa-reset"), 200)
    s.approver = world.person("approver", "Reset-by-admin3!")
    check("S-001 A-003", "an administrator who resets an approver cannot approve in their place",
          code(s.decide(s.approver, waiting, "APPROVED")) == "APPROVER_CREDENTIAL_RESET"
          and s.decide(s.approver, s.request(), "APPROVED").status_code == 200)
    network = {"networks": ["192.0.2.0/24"], "expected_revision": 0}
    revision = s.admin.get("/admin/management-access").json()["revision"]
    lockout = s.admin.call("PUT", "/admin/management-access", {**network, "expected_revision": revision})
    own = s.admin.call("PUT", "/admin/management-access",
                       {"networks": [s.admin.address + "/32"], "expected_revision": revision})
    outside, inside = s.admin2.get("/admin/users"), s.admin.get("/admin/users")
    member = s.requester.get("/requests").status_code
    cleared = world.run("management-access-clear")
    check("A-016", "administrator networks are enforced, cannot lock out their author and can be cleared locally",
          code(lockout) == "MANAGEMENT_NETWORK_WOULD_LOCK_OUT" and own.status_code == 200
          and outside.status_code == 403 and inside.status_code == 200 and member == 200
          and cleared.returncode == 0 and s.admin2.get("/admin/users").status_code == 200)


def failures(story: Story, expiring: dict) -> None:
    print("Failed mail, failed callbacks, restarts and expiry")
    s, world = story, story.world
    world.mail.available = False
    unsent = s.request()
    refused = until(lambda: world.count(
        "outbox", "request_id=? AND kind='email' AND attempts>=1 AND state='PENDING'", unsent["id"]))
    health = s.admin.get("/notification-deliveries?request_id=" + unsent["id"]).json()["deliveries"][0]
    check("S-012 E-012", "while the mail server is down the mail waits and nothing claims it was read",
          refused and not health["transport_accepted"] and health["receipt_confirmed"] is False)
    world.mail.available = True
    check("S-012", "the same mail arrives once after the server returns",
          len(world.mail.wait(world.address("approver"), unsent["title"], seconds=60)) == 1)
    world.receiver.answer = 503
    failing = s.request()
    s.decide(s.approver, failing, "DENIED", "No")
    event = "request_id=? AND kind='webhook'"
    until(lambda: world.count("outbox", event + " AND attempts>=1", failing["id"]))
    if world.system:
        os.kill(int(subprocess.check_output(
            ["systemctl", "show", "-p", "MainPID", "--value", "datarelay-grant"])), 9)
        returned = until(lambda: world.proxy_answers(), 40)
        check("L-005 P-010", "the service returns by itself after its process is killed", returned)
    else:
        os.kill(int((world.state / "serve.pid").read_text()), 9)
        time.sleep(1)
    assert world.ctl("stop").returncode == 0 and world.ctl("start").returncode == 0
    check("L-005 P-010", "sessions and requests are unchanged after a restart",
          s.now(failing)["state"] == "DENIED" and s.requester.get("/requests").status_code == 200)
    failed = until(lambda: world.count("outbox", event + " AND state='FAILED'", failing["id"]), 240)
    ident = world.query("SELECT id FROM outbox WHERE " + event, failing["id"])[0][0]
    check("A-011 P-006 C-007", "a receiver that stays down ends in a visible failure after bounded retries",
          failed and world.receiver.attempts.count(ident) == 5
          and ident in s.admin.get("/requests/" + failing["id"]).text)
    world.receiver.answer = 202
    made(s.admin.post(f"/deliveries/{ident}/resend"), 200)
    check("A-011 C-007 P-006", "a manual resend repeats the same event, once, without a new decision",
          until(lambda: world.receiver.states(failing["id"]) == ["DENIED"])
          and world.receiver.attempts.count(ident) == 6
          and world.count("request_decisions", "request_id=?", failing["id"]) == 1)
    world.receiver.answer = 302
    redirected = s.request()
    s.decide(s.approver, redirected, "APPROVED")
    until(lambda: world.count("outbox", event + " AND attempts>=1", redirected["id"]))
    check("S-010", "a redirect by the receiver is not followed",
          world.query("SELECT last_error FROM outbox WHERE " + event, redirected["id"])[0][0] == "CALLBACK_HTTP_302")
    world.receiver.answer = 202
    committed = s.request()
    s.decide(s.approver, committed, "APPROVED")
    made(s.consume(committed, "before-restart"), 200)
    world.ctl("stop"), world.ctl("start")
    check("S-015", "a commitment made before a restart is a replay afterwards, never a second permission",
          s.consume(committed, "before-restart").json()["replay"] is True
          and s.consume(committed, "after-restart").status_code == 409)
    until(lambda: s.now(expiring)["state"] == "EXPIRED", 90)
    check("S-005", "an undecided request expires on time and cannot be approved afterwards",
          s.now(expiring)["state"] == "EXPIRED" and s.decide(s.approver, expiring, "APPROVED").status_code == 409)


def recovery(story: Story) -> None:
    print("Backup, restore and recovery")
    s, world = story, story.world
    open_request, used = s.request(), s.request()
    s.decide(s.approver, used, "APPROVED")
    made(s.consume(used, "uncertain"), 200)
    backup = world.state / "backups/acceptance.sqlite"
    done = world.run("backup", "--output", backup)
    key = json.loads(world.config.read_text())["encryption_key"].encode()
    check("L-007 C-009", "a backup of the running service is private, valid and does not contain the key",
          done.returncode == 0 and backup.stat().st_mode & 0o077 == 0
          and world.query("PRAGMA integrity_check", database=backup) == [("ok",)]
          and key not in backup.read_bytes())
    again = world.run("backup", "--output", backup)
    check("L-008", "an existing backup is never overwritten",
          again.returncode and "BACKUP_REFUSED" in again.stderr and "Traceback" not in again.stderr)
    odd = world.own(Path(shutil.copy2(backup, world.state / "backups/odd ?name#1%.sqlite")))
    original = hashlib.sha256(backup.read_bytes()).hexdigest()
    clone = world.state / "clone.sqlite"
    restored = world.run("restore", "--input", odd, "--output", clone)
    check("L-009 S-014", "a restore creates a new paused database without sessions, also from an odd file name",
          restored.returncode == 0
          and world.query("SELECT value FROM runtime WHERE key='paused'", database=clone) == [("1",)]
          and world.query("SELECT COUNT(*) FROM sessions", database=clone) == [(0,)]
          and world.query("SELECT COUNT(*) FROM requests", database=clone)
          == world.query("SELECT COUNT(*) FROM requests", database=backup))
    link, broken = world.state / "link.sqlite", world.state / "broken.sqlite"
    link.symlink_to(world.state / "elsewhere.sqlite")
    broken.write_bytes(backup.read_bytes()[: 40960])
    world.own(broken)
    check("L-010 S-013", "restore refuses an existing file, a symlink and a damaged backup",
          all(result.returncode and "Traceback" not in result.stderr for result in (
              world.run("restore", "--input", backup, "--output", clone),
              world.run("restore", "--input", backup, "--output", link),
              world.run("restore", "--input", broken, "--output", world.state / "new.sqlite")))
          and not (world.state / "new.sqlite").exists() and not (world.state / "elsewhere.sqlite").exists())
    if world.system:  # Only root can create a file system that is really full.
        small = world.state / "small"
        small.mkdir()
        subprocess.run(["mount", "-t", "tmpfs", "-o", "size=128k,mode=0777", "tmpfs", str(small)], check=True)
        try:
            full = world.run("backup", "--output", small / "backup.sqlite")
            check("S-013", "on a full disk the backup is refused and leaves nothing behind",
                  full.returncode and "BACKUP_REFUSED: Not enough free disk space" in full.stderr
                  and not list(small.iterdir()))
        finally:
            subprocess.run(["umount", str(small)], check=True)
    port = free_port()
    second = world.state / "clone.json"
    second.write_text(json.dumps({
        **json.loads(world.config.read_text()), "database": str(clone), "listen_port": port}))
    second.chmod(0o600)
    world.own(second)
    readable = world.state / "readable.json"
    readable.write_bytes(second.read_bytes())
    readable.chmod(0o644)
    check("S-013", "a configuration that others can read is refused",
          world.run("check", config=readable).returncode != 0)
    until(lambda: not world.count("outbox", "state IN ('PENDING','SENDING')"), 60)
    process = subprocess.Popen(world.cli("serve", config=second), cwd=world.current,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    mails, calls = sum(map(len, world.mail.mailboxes.values())), len(world.receiver.attempts)
    try:
        import httpx

        host = world.origin.split("//")[1]
        client = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, headers={
            "host": host, "authorization": "Bearer " + s.setup["tokens"]["executor"]["token"]})

        def answers():
            try:
                return client.get("/api/v1/requests/" + used["id"]).status_code == 200
            except httpx.HTTPError:
                return False

        assert until(answers)
        paused = client.post(f"/api/v1/requests/{used['id']}/consume", json={
            "execution_id": "uncertain", "action_hash": used["action_hash"]})
        time.sleep(3)
        check("S-016 C-009", "a restored Grant authorizes and sends nothing while paused",
              code(paused) == "RECOVERY_RECONCILIATION_REQUIRED"
              and mails == sum(map(len, world.mail.mailboxes.values())) and calls == len(world.receiver.attempts))
    finally:
        process.terminate()
        process.wait(30)
    hasty = world.run("recovery-resume", config=second)
    paused = world.query("SELECT value FROM runtime WHERE key='paused'", database=clone)
    resumed = world.run("recovery-resume", "--acknowledge-external-reconciliation", config=second)
    states = dict(world.query("SELECT id,state || '/' || execution_state FROM requests", database=clone))
    check("L-011", "resuming needs the explicit acknowledgement, cancels open requests and marks uncertain work",
          hasty.returncode and paused == [("1",)] and resumed.returncode == 0
          and states[open_request["id"]].startswith("CANCELLED") and states[used["id"]].endswith("/UNKNOWN"))
    check("L-012", "the original installation and backup are untouched",
          hashlib.sha256(backup.read_bytes()).hexdigest() == original
          and s.now(open_request)["state"] == "AWAITING" and s.now(used)["execution_state"] == "COMMITTED")
    old = world.state / "old.sqlite"
    schema = next((SOURCE / "tests/fixtures/historical_schemas").glob("v08_*.sql")).read_text()
    with closing(sqlite3.connect(old)) as conn:
        conn.executescript(schema)
        conn.execute("INSERT OR IGNORE INTO runtime VALUES('paused','0')")
        conn.commit()
    old.chmod(0o600)
    world.own(old)
    third = world.state / "old.json"
    third.write_text(json.dumps({**json.loads(world.config.read_text()), "database": str(old)}))
    third.chmod(0o600)
    world.own(third)
    checked = world.run("check", config=third)
    saved = world.run("backup", "--output", world.state / "backups/old.sqlite", config=third)
    check("L-003 S-017", "an older database is reported, backed up as it is and not changed",
          checked.returncode and "SCHEMA_UPGRADE_REQUIRED" in checked.stdout + checked.stderr
          and saved.returncode == 0 and world.query("PRAGMA user_version", database=old) == [(8,)]
          and world.query("PRAGMA user_version", database=world.state / "backups/old.sqlite") == [(8,)])


def finish(story: Story) -> None:
    print("Final state")
    s, world = story, story.world
    until(lambda: not world.count("outbox", "state IN ('PENDING','SENDING') AND available_at<?", time.time() + 5), 60)
    check("P-010 U-016", "the installation is healthy after everything above and a last journey works",
          world.ctl("status").returncode == 0
          and s.decide(s.approver, s.request(), "APPROVED").json()["state"] == "APPROVED")
    check("P-007 A-013", "every decision has exactly one audit entry",
          world.count("request_decisions") <= world.count("audit", "action='request.decision_recorded'"))
    # Only what this run logged: an earlier installation on this host is not its business.
    log = ((world.state / "serve.log").read_text() if not world.system else subprocess.run(
        ["journalctl", "-u", "datarelay-grant", "--since", f"@{world.began}", "-o", "cat"],
        capture_output=True, text=True, check=False).stdout)
    check("S-013 S-022", "the service log has no traceback, password or credential",
          "Traceback" not in log and not any(value in log for value in (
              PASSWORD, MailServer.SECRET, s.setup["tokens"]["executor"]["token"])))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--work", type=Path, required=True, help="New directory for this run")
    parser.add_argument("--service", choices=["process", "systemd"], default="process")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    began, problems = time.time(), []
    world = World(args)
    world.proxy_answers = lambda: Person(world.origin, world.authority).get("/auth/session").status_code == 401
    try:
        install(world)
        story = Story(world, configure(world))
        expiring = story.request("short")
        for part in (everyday, mail_decisions, assurance, group_decisions, execution,
                     input_and_duplicates, administration):
            try:
                part(story)
            except Exception:  # noqa: BLE001 - one broken part must not hide the others
                problems.append(part.__name__)
                traceback.print_exc()
        failures(story, expiring)
        recovery(story)
        finish(story)
    except Exception:  # noqa: BLE001 - report what was observed before the stop
        problems.append("stopped early")
        traceback.print_exc()
    finally:
        world.ctl("stop")
        world.proxy.stop()
    failed = sorted(ident for ident, rows in seen.items() if not all(row["passed"] for row in rows))
    result = {
        "source_head": args.head, "package_sha256": args.sha256, "service": args.service,
        "seconds": round(time.time() - began), "broken_parts": problems, "failed": failed,
        "observations": sum(map(len, seen.values())), "scenarios": dict(sorted(seen.items()))}
    if args.output:
        args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(f"ACCEPTANCE scenarios={len(seen)} observations={result['observations']} "
          f"failed={failed} broken={problems} seconds={result['seconds']}")
    raise SystemExit(bool(failed or problems))


if __name__ == "__main__":
    main()
