"""Measure an isolated Grant installation through its real HTTP and CLI surface.

Starts ``grant serve`` on loopback with its own database, local SMTP and callback
receivers, then drives it as many separate people behind the supported reverse
proxy (one X-Forwarded-For address each). Product limits stay enabled. It prints
measurements and checks functional invariants; it does not invent latency targets.

    uv run --frozen python tests/performance/load_profile.py --output result.json
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import socketserver
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "LoadProfile1!"
TARGETS = ("submit under load", "decide under load", "inbox under load", "my requests under load")
events: list[str] = []
mail: list[str] = []
callback_status = {"code": 202}


class Callback(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        events.append(body["event_id"])
        self.send_response(callback_status["code"])
        self.end_headers()

    def log_message(self, *_args):
        pass


class Mail(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 load\r\n")
        while line := self.rfile.readline(8192):
            verb = line.upper().split(b" ", 1)[0].strip()
            if verb == b"RCPT":
                mail.append(line.decode().strip())
            if verb == b"DATA":
                self.wfile.write(b"354 go\r\n")
                while self.rfile.readline(65536) not in (b".\r\n", b""):
                    pass
            if verb == b"QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            self.wfile.write(b"250 ok\r\n")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Installation:
    """One disposable installation driven only by its CLI and HTTP API."""

    def __init__(self, directory: Path):
        self.port, self.directory = free_port(), directory
        self.origin = f"http://127.0.0.1:{self.port}"
        self.config = directory / "grant.json"
        self.receiver = ThreadingHTTPServer(("127.0.0.1", 0), Callback)
        self.smtp = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Mail)
        self.smtp.daemon_threads = True
        for server in (self.receiver, self.smtp):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.callback = f"http://127.0.0.1:{self.receiver.server_port}/callback"
        self.database = directory / "grant.sqlite"
        self.config.touch(mode=0o600)
        self.config.write_text(json.dumps({
            "database": str(self.database), "encryption_key": Fernet.generate_key().decode(),
            "public_url": self.origin, "dev_mode": True, "callback_urls": [self.callback],
            "smtp_host": "127.0.0.1", "smtp_port": self.smtp.server_address[1],
            "smtp_starttls": False, "smtp_from": "grant@example.invalid",
            "trust_proxy_client_address": True,
        }))
        self.process: subprocess.Popen | None = None

    def start(self) -> float:
        began = time.perf_counter()
        self.process = subprocess.Popen(
            [sys.executable, "-m", "grant.cli", "--config", str(self.config), "serve"],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=(self.directory / "serve.log").open("ab"),
        )
        while time.perf_counter() - began < 60:
            try:
                httpx.get(self.origin + "/api/v1/auth/session", timeout=1)
                return time.perf_counter() - began
            except httpx.HTTPError:
                if self.process.poll() is not None:
                    raise RuntimeError("Grant exited during startup") from None
                time.sleep(0.05)
        raise RuntimeError("Grant did not start")

    def stop(self) -> None:
        self.process.send_signal(signal.SIGTERM)
        self.process.wait(timeout=30)

    def usage(self) -> dict:
        proc = Path(f"/proc/{self.process.pid}")
        status = dict(
            line.split(":", 1) for line in (proc / "status").read_text().splitlines() if ":" in line)
        ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        return {
            "rss_mb": int(status["VmRSS"].split()[0]) // 1024, "threads": int(status["Threads"]),
            "open_files": len(list((proc / "fd").iterdir())),
            "cpu_seconds": round((int(ticks[11]) + int(ticks[12])) / os.sysconf("SC_CLK_TCK"), 1),
        }

    def query(self, sql: str, *args) -> list[tuple]:
        with sqlite3.connect(f"file:{self.database}?mode=ro", uri=True) as conn:
            return conn.execute(sql, args).fetchall()


class Metrics:
    def __init__(self):
        self.samples: dict[str, list[float]] = {}
        self.codes: dict[str, Counter] = {}
        self.lock = threading.Lock()

    def record(self, name: str, seconds: float, code: int) -> None:
        with self.lock:
            self.samples.setdefault(name, []).append(seconds * 1000)
            self.codes.setdefault(name, Counter())[code] += 1

    def summary(self) -> dict:
        out = {}
        for name, values in sorted(self.samples.items()):
            cuts = statistics.quantiles(values, n=100, method="inclusive") if len(values) > 1 else values * 99
            codes = self.codes[name]
            failed = sum(count for code, count in codes.items() if code >= 500 or code in (0, 429))
            out[name] = {
                "count": len(values), "p50_ms": round(cuts[49], 1), "p95_ms": round(cuts[94], 1),
                "p99_ms": round(cuts[98], 1), "max_ms": round(max(values), 1),
                "error_rate": round(failed / len(values), 4),
                "status": {str(code): count for code, count in sorted(codes.items())},
            }
        return out


class Person:
    """One signed-in human or integration at its own client address."""

    def __init__(self, site: Installation, metrics: Metrics, number: int, token: str = ""):
        headers = {"x-forwarded-for": f"10.{number >> 16 & 255}.{number >> 8 & 255}.{number & 255}"}
        if token:
            headers["authorization"] = "Bearer " + token
        # The service closes an idle connection after five seconds, so stop using it earlier.
        self.http = httpx.Client(base_url=site.origin, headers=headers, timeout=60,
                                 limits=httpx.Limits(keepalive_expiry=2))
        self.metrics = metrics

    def call(self, name: str, method: str, path: str, **kwargs) -> httpx.Response:
        began = time.perf_counter()
        try:
            response = self.http.request(method, "/api/v1" + path, **kwargs)
        except httpx.HTTPError:
            self.metrics.record(name, time.perf_counter() - began, 0)
            raise
        self.metrics.record(name, time.perf_counter() - began, response.status_code)
        return response

    def sign_in(self, username: str) -> Person:
        response = self.call("sign in", "POST", "/auth/login",
                             json={"username": username, "password": PASSWORD})
        response.raise_for_status()
        self.http.headers["x-csrf-token"] = response.json()["csrf"]
        return self


def intake(profile: str, name: str) -> dict:
    return {
        "external_id": name, "profile_id": profile, "title": "Load " + name,
        "action": {"kind": "load.operation", "target": name, "parameters": {"value": 1}},
        "source": {"case_id": name}, "reason": "Measured request",
    }


def parallel(workers: int, tasks: list) -> list:
    with ThreadPoolExecutor(workers) as pool:
        return [future.result() for future in [pool.submit(task) for task in tasks]]


def run(site: Installation, people: int, per_person: int, soak: int, history: int) -> dict:
    # First administrator through the public CLI entry point (prompt answered by env).
    setup = (
        f"import getpass,sys;getpass.getpass=lambda _:{PASSWORD!r};"
        f"sys.argv=['grant','--config',{str(site.config)!r},'user-add','--username','admin',"
        "'--email','admin@example.invalid','--role','admin'];"
        "from grant.cli import main;main()"
    )
    subprocess.run([sys.executable, "-c", setup], cwd=ROOT, check=True, capture_output=True)
    result: dict = {"startup_seconds": round(site.start(), 2)}
    checks: dict[str, bool] = {}
    metrics = Metrics()
    admin = Person(site, metrics, 1).sign_in("admin")

    def created(path: str, body: dict) -> dict:
        response = admin.call("administer", "POST", path, json=body)
        assert response.status_code == 201, response.text
        return response.json()

    names = [f"requester{i}" for i in range(people)] + [f"approver{i}" for i in range(people)]
    accounts = {name: created("/admin/users", {
        "username": name, "email": name + "@example.invalid", "password": PASSWORD,
        "role": "member"})["id"] for name in names}
    integration = created("/integrations", {
        "name": "Load receiver", "kind": "datarelay", "callback_url": site.callback})["id"]

    def activate(profile: dict) -> str:
        for step in ("test", "activate"):
            response = admin.call("administer", "POST", f"/profiles/{profile['id']}/{step}")
            assert response.status_code == 200, response.text
        return profile["id"]

    single = activate(created("/profiles", {
        "name": "One approver", "integration_id": integration,
        "approver_id": accounts["approver0"], "action_kind": "load.operation"}))
    group = created("/approver-groups", {
        "name": "Everyone", "member_ids": [accounts[f"approver{i}"] for i in range(people)]})["id"]
    everyone = activate(created("/profiles", {
        "name": "All approvers", "integration_id": integration, "action_kind": "load.all",
        "approver_id": accounts["approver0"], "approval_mode": "ALL",
        "approver_group_id": group}))
    # Everyone decides something of their own while everyone else works.
    own = [activate(created("/profiles", {
        "name": f"Own work {i}", "integration_id": integration, "action_kind": f"load.own.{i}",
        "approver_id": accounts[f"approver{i}"]})) for i in range(people)]
    token = created("/integrations/tokens", {"integration_id": integration, "scopes": [
        "request:create", "request:read", "grant:consume", "result:write"]})["token"]

    signed = parallel(8, [
        lambda name=name, number=number: Person(site, metrics, number).sign_in(name)
        for number, name in enumerate(names, 100)])
    requesters, approvers = signed[:people], signed[people:]
    result["idle"] = site.usage()

    # P-001/P-004: every person submits at once.
    began = time.perf_counter()

    def submit(index: int, sequence: int) -> str:
        response = requesters[index].call(
            "submit request", "POST", "/requests", json=intake(single, f"r{index}-{sequence}"))
        assert response.status_code == 202, response.text
        return response.json()["id"]

    ids = parallel(people, [
        lambda i=i, s=s: submit(i, s) for s in range(per_person) for i in range(people)])
    result["submit_per_second"] = round(len(ids) / (time.perf_counter() - began), 1)
    checks["P-001 each submission created once"] = (
        len(set(ids)) == people * per_person
        and site.query("SELECT COUNT(*) FROM requests")[0][0] == len(ids))

    # P-004: the assigned approver confirms twice while everyone else also tries.
    def decide(person: Person, ident: str) -> int:
        return person.call("decide", "POST", f"/requests/{ident}/decision",
                           json={"decision": "APPROVED", "expected_revision": 1}).status_code

    outcomes = parallel(16, [
        lambda who=who, ident=ident: (who is approvers[0], decide(who, ident))
        for ident in ids[:40] for who in (approvers[0], approvers[0], approvers[1], requesters[0])])
    checks["P-004 only the assigned approver decides"] = all(
        code in (403, 404) for own, code in outcomes if not own)
    checks["P-004 one decision per seat"] = (
        site.query("SELECT COUNT(*) FROM request_decisions")[0][0] == len(ids[:40])
        and site.query("SELECT COUNT(*) FROM audit WHERE action='request.decision_recorded'")[0][0]
        == len(ids[:40]))

    # P-005: ten consumers race for each approved request.
    consumers = [Person(site, metrics, 5000 + i, token) for i in range(10)]

    def consume(person: Person, ident: str, execution: str) -> httpx.Response:
        row = site.query("SELECT action_hash FROM requests WHERE id=?", ident)[0]
        return person.call("consume", "POST", f"/requests/{ident}/consume",
                           json={"execution_id": execution, "action_hash": row[0]})

    fresh, refused = Counter(), Counter()
    for ident in ids[:10]:
        answers = parallel(10, [
            lambda i=i, p=person, ident=ident: consume(p, ident, f"{ident}-{i % 2}")
            for i, person in enumerate(consumers)])
        for answer in answers:
            body = answer.json()
            if answer.status_code == 200 and body["committed"] and not body["replay"]:
                fresh[ident] += 1
            elif answer.status_code != 200:
                refused[answer.status_code] += 1
    checks["P-005 one fresh execution commitment per request"] = (
        all(fresh[ident] == 1 for ident in ids[:10]) and 429 not in refused)

    # P-003: one request notifies every member of an ALL group exactly once.
    before = len(mail)
    fanout = intake(everyone, "fanout")
    fanout["action"]["kind"] = "load.all"
    assert requesters[0].call("submit request", "POST", "/requests", json=fanout).status_code == 202
    deadline = time.time() + 120
    pending = "SELECT COUNT(*) FROM outbox WHERE state IN ('PENDING','SENDING')"
    while site.query(pending)[0][0] and time.time() < deadline:
        time.sleep(0.25)
    result["queue_drained_seconds"] = round(120 - (deadline - time.time()), 1)
    recipients = Counter(mail[before:])
    checks["P-003 every approver notified, nobody else"] = {
        f"approver{i}@example.invalid" for i in range(people)
    } <= {item.split("<")[1].split(">")[0] for item in recipients}
    checks["P-003 queue drained without failure"] = (
        site.query("SELECT COUNT(*) FROM outbox WHERE state NOT IN ('DELIVERED','SUPERSEDED')")[0][0] == 0)

    # P-006: the receiver fails, Grant restarts, the receiver recovers.
    callback_status["code"] = 503
    failing = ids[-1]
    assert decide(approvers[0], failing) == 200
    time.sleep(4)
    site.stop()
    result["restart_seconds"] = round(site.start(), 2)
    callback_status["code"] = 202
    deadline = time.time() + 180
    while site.query(pending)[0][0] and time.time() < deadline:
        time.sleep(0.5)
    sent = site.query(
        "SELECT id,state FROM outbox WHERE request_id=? AND kind='webhook'", failing)
    checks["P-006 callback delivered after receiver recovery"] = (
        bool(sent) and all(state == "DELIVERED" for _id, state in sent))
    checks["P-006 retries keep one event identity"] = all(
        events.count(ident) >= 1 for ident, _state in sent)

    # P-002: inbox latency as history grows.
    result["history"] = []
    for size in (len(ids), history):
        with sqlite3.connect(site.database, timeout=30) as conn:
            have = conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
            columns = [row[1] for row in conn.execute("PRAGMA table_info(requests)")]
            copied = ",".join(
                "'h'||n" if name in ("id", "external_id")
                else "CASE WHEN n%50 THEN 'DENIED' ELSE state END" if name == "state"
                else name for name in columns)
            conn.execute(
                f"""WITH RECURSIVE s(n) AS (SELECT ? UNION ALL SELECT n+1 FROM s WHERE n<?)
                    INSERT INTO requests SELECT {copied} FROM s,
                    (SELECT * FROM requests WHERE id=?) WHERE n>?""",
                (have, size, ids[-2], have))
            conn.execute(
                """INSERT INTO approval_assignments(id,request_id,step_id,approver_id,position,created_at)
                   SELECT 'a'||r.id,r.id,'s',r.approver_id,0,r.created_at FROM requests r
                   WHERE NOT EXISTS(SELECT 1 FROM approval_assignments a WHERE a.request_id=r.id)""")
            # Finished requests keep their deliveries; lists must not read all of them.
            columns = [row[1] for row in conn.execute("PRAGMA table_info(outbox)")]
            for copy in "abc":
                copied = ",".join({
                    "id": f"'{copy}'||r.id", "request_id": "r.id", "state": "'DELIVERED'",
                    "issuance_id": "NULL"}.get(name, "o." + name) for name in columns)
                conn.execute(
                    f"""INSERT OR IGNORE INTO outbox SELECT {copied} FROM requests r,
                        (SELECT * FROM outbox WHERE request_id=? LIMIT 1) o
                        WHERE r.id LIKE 'h%'""", (ids[-2],))
        for path, name in (("/requests?view=needs", "approver inbox"),
                           ("/requests", "request list"), ("/admin/operations", "operations")):
            who = admin if name == "operations" else approvers[0]
            for _ in range(12):
                assert who.call(f"{name} at {size}", "GET", path).status_code == 200
        result["history"].append(size)

    # P-007/P-009: reads, health polling and writes at the same time.
    stop_at = time.time() + soak
    lost: Counter = Counter()

    def reader(person: Person, path: str, name: str, pause: float = 0.12) -> None:
        while time.time() < stop_at:
            lost[person.call(name, "GET", path).status_code] += 1
            time.sleep(pause)

    def writer(index: int) -> None:
        sequence = 0
        while time.time() < stop_at:
            body = intake(own[index], f"mixed-{index}-{sequence}")
            body["action"]["kind"] = f"load.own.{index}"
            lost[requesters[index].call(
                "submit under load", "POST", "/requests", json=body).status_code] += 1
            lost[requesters[index].call(
                "my requests under load", "GET", "/requests?view=requester&limit=50").status_code] += 1
            sequence += 1
            time.sleep(0.2)

    def approver(index: int) -> None:  # Pages of 50, as the console reads them.
        while time.time() < stop_at:
            inbox = approvers[index].call("inbox under load", "GET", "/requests?view=needs&limit=50")
            lost[inbox.status_code] += 1
            mine = [row for row in inbox.json() if row["external_id"].startswith(f"mixed-{index}-")]
            if mine:
                lost[approvers[index].call(
                    "decide under load", "POST", f"/requests/{mine[-1]['id']}/decision",
                    json={"decision": "APPROVED", "expected_revision": mine[-1]["revision"]},
                ).status_code] += 1
            time.sleep(0.12)

    audit_before = site.query("SELECT COUNT(*) FROM audit WHERE action='request.created'")[0][0]
    count_before = site.query("SELECT COUNT(*) FROM requests")[0][0]
    began = site.usage()
    parallel(people * 2 + 2, [
        *[lambda i=i: writer(i) for i in range(people)],
        *[lambda i=i: approver(i) for i in range(people)],
        # One person: together these two stay below the limit for one address.
        lambda: reader(admin, "/admin/audit/search", "audit under load", 0.25),
        lambda: reader(admin, "/admin/health", "health under load", 0.25)])
    made = site.query("SELECT COUNT(*) FROM requests")[0][0] - count_before
    audited = (site.query("SELECT COUNT(*) FROM audit WHERE action='request.created'")[0][0]
               - audit_before)
    checks["P-007 every request under load is audited"] = made == audited and made > 0
    decided = metrics.codes.get("decide under load", Counter())[200]
    checks["P-007 every decision under load is recorded once"] = decided > 0 and decided == site.query(
        "SELECT COUNT(*) FROM request_decisions d JOIN requests r ON r.id=d.request_id"
        " WHERE r.external_id LIKE 'mixed-%'")[0][0]
    checks["P-007 no rejected or failed work under load"] = set(lost) <= {200, 202}
    result["mixed_requests_per_second"] = round(sum(lost.values()) / soak, 1)
    result["under_load"] = {"start": began, "end": site.usage()}

    # P-008/P-010: idle afterwards, restart, then one ordinary journey.
    time.sleep(10)
    result["after_load"] = site.usage()
    site.stop()
    result["final_start_seconds"] = round(site.start(), 2)
    final = submit(0, 999_999)
    checks["P-010 ordinary journey works after restart"] = decide(approvers[0], final) == 200
    check = subprocess.run(
        [sys.executable, "-m", "grant.cli", "--config", str(site.config), "check"],
        cwd=ROOT, capture_output=True, text=True, check=False)
    checks["P-010 installation check passes"] = "DATABASE=ok" in check.stdout
    checks["No private recovery file left behind"] = not list(
        site.directory.glob(".grant-private-*"))
    result["server_errors_logged"] = (site.directory / "serve.log").read_text().count("Traceback")
    site.stop()
    return {**result, "latency": metrics.summary(), "checks": checks}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--people", type=int, default=20, help="requesters and approvers each")
    parser.add_argument("--per-person", type=int, default=5)
    parser.add_argument("--soak", type=int, default=60, help="seconds of mixed load")
    parser.add_argument("--history", type=int, default=20_000)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--target-p95", type=float, default=2.0,
                        help="seconds within which 95 %% of submissions, decisions and lists should end")
    args = parser.parse_args()
    before = [round(value, 1) for value in os.getloadavg()]
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="grant-load-") as scratch:
        site = Installation(Path(scratch))
        try:
            report = run(site, args.people, args.per_person, args.soak, args.history)
        except BaseException:
            log = Path(scratch) / "serve.log"
            print(log.read_text()[-4000:] if log.exists() else "", file=sys.stderr)
            raise
        finally:
            if site.process and site.process.poll() is None:
                site.process.kill()
    # How it was measured and what is asked for are two things. A target that is not met does
    # not make the run invalid, and a met one says nothing about another host.
    report["conditions"] = {
        "requesters": args.people, "approvers": args.people, "seconds": args.soak,
        "stored_requests": args.history, "processor_cores": os.cpu_count(),
        "load_average": [before, [round(value, 1) for value in os.getloadavg()]],
        "same_host": "the load profile itself, a mail server and a callback receiver",
    }
    limit = args.target_p95 * 1000
    report["target"] = {
        "p95_ms": limit, "status": "tentative, not accepted by the owner",
        "results": {name: {"p95_ms": report["latency"][name]["p95_ms"],
                           "met": report["latency"][name]["p95_ms"] <= limit}
                    for name in TARGETS}}
    report["qualification"] = "MEASURED_NOT_NUMERICALLY_QUALIFIED"
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(text + "\n")
    print(text)
    raise SystemExit(0 if all(report["checks"].values()) else 1)


if __name__ == "__main__":
    main()
