"""Does limiting the requests at work lose throughput, grow a queue or starve anybody?

Uses the disposable installation of ``load_profile.py`` with a large history and audit log.
Everybody works on: more people than places, long audit exports, a write lock held by another
program, people signing in without pause, and everybody at the same moment. For each case it
prints throughput, waiting times and how unevenly people were served.

    uv run --frozen python tests/performance/contention_profile.py --output result.json
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from load_profile import PASSWORD, ROOT, Installation, Metrics, Person, intake, parallel

PEOPLE = 50
EXPORT = "/admin/audit/export?limit=1000&offset=100000&search=load"
ADMIN_READS = (
    "/admin/audit/search?search=zzz", EXPORT, "/admin/operations", "/admin/operational-readiness",
    "/admin/configuration/export-v2", "/admin/users", "/admin/sessions", "/admin/health",
    "/profiles", "/approver-groups", "/integrations", "/requests?limit=50", "/requests?limit=50&search=zzz",
)


def milliseconds(values: list[float]) -> dict:
    ordered = sorted(values)
    return {name: round(ordered[min(len(ordered) - 1, int(len(ordered) * share))] * 1000)
            for name, share in (("p50", 0.5), ("p95", 0.95), ("max", 1))}


class Profile:
    def __init__(self, site: Installation, history: int, audit: int):
        self.site, self.metrics, self.result = site, Metrics(), {}
        setup = (
            f"import getpass,sys;getpass.getpass=lambda _:{PASSWORD!r};"
            f"sys.argv=['grant','--config',{str(site.config)!r},'user-add','--username','admin',"
            "'--email','admin@example.invalid','--role','admin'];from grant.cli import main;main()")
        subprocess.run([sys.executable, "-c", setup], cwd=ROOT, check=True, capture_output=True)
        site.start()
        self.admin = Person(site, self.metrics, 1).sign_in("admin")
        roles = [role + str(i) for role in ("requester", "approver") for i in range(PEOPLE)]
        ids = {name: self.created("/admin/users", {
            "username": name, "email": name + "@example.invalid", "password": PASSWORD,
            "role": "member"}) for name in roles}
        receiver = self.created("/integrations", {
            "name": "Receiver", "kind": "datarelay", "callback_url": site.callback})
        self.policies = []
        for i in range(PEOPLE):
            policy = self.created("/profiles", {
                "name": f"Own {i}", "integration_id": receiver, "action_kind": f"load.own.{i}",
                "approver_id": ids[f"approver{i}"]})
            for step in ("test", "activate"):
                assert self.admin.http.post(f"/api/v1/profiles/{policy}/{step}").status_code == 200
            self.policies.append(policy)
        people = parallel(4, [
            lambda name=name, n=n: Person(site, self.metrics, n).sign_in(name)
            for n, name in enumerate(roles, 100)])
        self.requesters, self.approvers = people[:PEOPLE], people[PEOPLE:]
        self.fill(self.submit(0, "seed").json()["id"], history, audit)

    def created(self, path: str, body: dict) -> str:
        answer = self.admin.http.post("/api/v1" + path, json=body)
        assert answer.status_code == 201, answer.text
        return answer.json()["id"]

    def body(self, person: int, name: str) -> dict:
        body = intake(self.policies[person], name)
        body["action"]["kind"] = f"load.own.{person}"
        return body

    def submit(self, person: int, name: str) -> httpx.Response:
        return self.requesters[person].http.post("/api/v1/requests", json=self.body(person, name))

    def fill(self, seed: str, history: int, audit: int) -> None:
        def copies(table: str, changed: dict[str, str], count: int, source: str, *args: str) -> None:
            names = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
            conn.execute(
                f"""WITH RECURSIVE s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s WHERE n<{count})
                    INSERT INTO {table} SELECT {",".join(changed.get(name, name) for name in names)}
                    FROM s,(SELECT * FROM {table} WHERE {source} LIMIT 1)""", args)

        with sqlite3.connect(self.site.database, timeout=30) as conn:
            copies("requests", {"id": "'h'||n", "external_id": "'h'||n", "state": "'DENIED'"},
                   history, "id=?", seed)
            copies("audit", {"id": "'x'||n", "request_id": f"'h'||(n%{history}+1)"},
                   audit, "action='request.created'")

    def phase(self, name: str, people: int, seconds: float, *others) -> list[tuple[float, float, str]]:
        """Everybody submits, reads and decides; the others do something that could be in the way."""
        stop, guard = time.time() + seconds, threading.Lock()
        waited, codes, served, log = defaultdict(list), Counter(), Counter(), []

        def go(person: Person, who: str, kind: str, method: str, path: str, **sent) -> httpx.Response:
            began = time.time()
            answer = person.http.request(method, "/api/v1" + path, **sent)
            with guard:
                waited[kind].append(time.time() - began)
                log.append((began, time.time() - began, kind))
                codes[f"{kind} {answer.status_code}"] += 1
                served[who] += 1
            return answer

        def requester(i: int) -> None:
            while time.time() < stop:
                go(self.requesters[i], f"requester{i}", "submit", "POST", "/requests",
                   json=self.body(i, f"{name}-{i}-{time.time()}"))
                go(self.requesters[i], f"requester{i}", "list", "GET", "/requests?view=requester&limit=50")
                time.sleep(0.2)

        def approver(i: int) -> None:
            while time.time() < stop:
                inbox = go(self.approvers[i], f"approver{i}", "list", "GET", "/requests?view=needs&limit=50")
                if inbox.status_code == 200 and inbox.json():
                    row = inbox.json()[-1]
                    go(self.approvers[i], f"approver{i}", "decide", "POST", f"/requests/{row['id']}/decision",
                       json={"decision": "APPROVED", "expected_revision": row["revision"]})
                time.sleep(0.12)

        def health() -> None:
            while time.time() < stop:
                go(self.admin, "admin", "health", "GET", "/admin/health")
                time.sleep(0.25)

        began = time.time()
        parallel(2 * people + 1 + len(others), [
            *[lambda i=i: requester(i) for i in range(people)],
            *[lambda i=i: approver(i) for i in range(people)], health,
            *[lambda other=other: other(stop, go) for other in others]])
        took = time.time() - began
        by_role = {role: [served[f"{role}{i}"] for i in range(people)] for role in ("requester", "approver")}
        self.keep(name, {
            "requests_per_second": round(sum(map(sum, by_role.values())) / took, 1),
            "waiting_ms": {kind: milliseconds(values) for kind, values in sorted(waited.items())},
            "answers": dict(sorted(codes.items())),
            "requests_of_one_person": {role: [min(counts), max(counts)] for role, counts in by_role.items()},
            "seconds_until_the_queue_was_empty": round(took - seconds, 2)})
        time.sleep(3)
        return log

    def keep(self, name: str, value: dict) -> None:
        self.result[name] = value
        print(name, json.dumps(value), flush=True)

    def run(self) -> None:
        alone = {}
        for path in ADMIN_READS:
            began = time.time()
            with httpx.Client(base_url=self.site.origin, headers=self.admin.http.headers,
                              cookies=self.admin.http.cookies, timeout=60) as once:
                code = once.get("/api/v1" + path).status_code
            alone[path] = [code, round((time.time() - began) * 1000)]
        self.keep("administrators' pages alone, status and ms", alone)
        for people in (9, 25, 50):
            self.phase(f"{people}+{people}", people, 20)

        def export(stop, go) -> None:
            while time.time() < stop:
                go(self.admin, "other", "audit export", "GET", EXPORT)
                time.sleep(0.05)

        self.phase("9+9 with 4 audit exports at a time", 9, 20, *[export] * 4)

        def locked_for(seconds: float):
            def hold(_stop, _go) -> None:
                time.sleep(4)
                conn = sqlite3.connect(self.site.database, timeout=30, isolation_level=None)
                conn.execute("BEGIN IMMEDIATE")
                self.locked = time.time(), time.time() + seconds
                time.sleep(seconds)
                conn.execute("ROLLBACK")
                conn.close()
            return hold

        for seconds in (6, 25):
            name = f"25+25, another program holds the write lock for {seconds} s"
            during = defaultdict(list)
            for began, took, kind in self.phase(name, 25, seconds + 10, locked_for(seconds)):
                if self.locked[0] <= began < self.locked[1]:
                    during[kind].append(took)
            self.keep(name + ", started meanwhile", {
                kind: {"count": len(values), **milliseconds(values)} for kind, values in during.items()})

        def signing_in(k: int, password: str, kind: str):
            def loop(stop, go) -> None:
                turn = 0
                while time.time() < stop:
                    turn += 1
                    # An own address each time: the limit on wrong attempts is not what is measured.
                    person = Person(self.site, self.metrics, 60_000 + k * 3000 + turn)
                    go(person, "other", kind, "POST", "/auth/login", json={
                        "username": f"requester{(k * 7 + turn) % PEOPLE}" if kind == "sign in"
                        else f"nobody{k}-{turn}", "password": password})
                    person.http.close()
            return loop

        self.phase("9+9 with 8 people signing in without pause", 9, 20,
                   *[signing_in(k, PASSWORD, "sign in") for k in range(8)])
        self.phase("9+9 with 16 wrong sign-ins without pause", 9, 20,
                   *[signing_in(20 + k, "wrong-password", "wrong sign-in") for k in range(16)])

        def at_once(count: int, call) -> dict:
            began, waits, codes = time.time(), [], Counter()

            def one(k: int) -> None:
                start = time.time()
                codes[str(call(k).status_code)] += 1
                waits.append(time.time() - start)

            parallel(count, [lambda k=k: one(k) for k in range(count)])
            return {"seconds": round(time.time() - began, 2), "answers": dict(codes), **milliseconds(waits)}

        self.keep("200 lists at the same moment", at_once(200, lambda k: self.approvers[
            k % PEOPLE].http.get("/api/v1/requests?view=needs&limit=50")))
        self.keep("200 submissions at the same moment", at_once(
            200, lambda k: self.submit(k % PEOPLE, f"burst-{k}")))
        self.keep("50 sign-ins at the same moment", at_once(50, lambda k: Person(
            self.site, self.metrics, 200_000 + k).http.post(
                "/api/v1/auth/login", json={"username": f"requester{k}", "password": PASSWORD})))
        self.result["usage"] = self.site.usage()
        self.result["server_errors_logged"] = (
            self.site.directory / "serve.log").read_text().count("Traceback")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=int, default=20_000)
    parser.add_argument("--audit", type=int, default=200_000)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="grant-load-") as scratch:
        site = Installation(Path(scratch))
        try:
            profile = Profile(site, args.history, args.audit)
            profile.run()
        finally:
            if site.process and site.process.poll() is None:
                site.stop()
    if args.output:
        args.output.write_text(json.dumps(profile.result, indent=2) + "\n")
    raise SystemExit(1 if profile.result["server_errors_logged"] else 0)


if __name__ == "__main__":
    main()
