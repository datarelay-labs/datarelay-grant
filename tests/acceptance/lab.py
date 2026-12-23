"""The world around one installed Grant: people, mailboxes, a receiver and a TLS proxy.

Nothing here imports Grant. Everything reaches it the way it is reached in use:
HTTPS through a reverse proxy, mail through an authenticated STARTTLS server,
callbacks to an HTTPS receiver with a private certificate, and the public CLI.
"""

from __future__ import annotations

import base64
import datetime
import email
import email.policy
import hashlib
import hmac
import json
import os
import pty
import re
import select
import shutil
import socket
import socketserver
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

PASSWORD = "Acceptance1!"
SIGNING_KEY = "acceptance-signing-key"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def private_authority(directory: Path) -> tuple[Path, Path]:
    """Create a CA and a localhost certificate; return (authority, certificate with key)."""
    now, day = datetime.datetime.now(datetime.UTC), datetime.timedelta(days=1)

    def certificate(name: str, issuer: str, key, signer, *extensions):
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
            .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - day).not_valid_after(now + 30 * day)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False))
        for extension, critical in extensions:
            builder = builder.add_extension(extension, critical)
        return builder.sign(signer, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)

    root, leaf = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    authority, server = directory / "authority.pem", directory / "localhost.pem"
    authority.write_bytes(certificate(
        "Grant acceptance CA", "Grant acceptance CA", root, root,
        (x509.BasicConstraints(ca=True, path_length=0), True),
        (x509.KeyUsage(
            digital_signature=False, content_commitment=False, key_encipherment=False,
            data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
            encipher_only=False, decipher_only=False), True)))
    server.write_bytes(certificate(
        "localhost", "Grant acceptance CA", leaf, root,
        (x509.SubjectAlternativeName([x509.DNSName("localhost")]), False),
    ) + leaf.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    server.chmod(0o600)
    return authority, server


class MailServer:
    """STARTTLS and sign-in are mandatory; each address has its own separate mailbox."""

    USER, SECRET = "grant-sender", "sender-secret"

    def __init__(self, certificate: Path):
        self.mailboxes: dict[str, list[email.message.EmailMessage]] = {}
        self.available, self.unauthenticated = True, 0
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate)
        world = self

        class Session(socketserver.StreamRequestHandler):
            def say(self, text: str) -> None:
                self.wfile.write(text.encode() + b"\r\n")

            def handle(self):
                if not world.available:
                    return self.say("421 not available")
                self.say("220 mail ready")
                secure = signed_in = False
                recipients: list[str] = []
                while line := self.rfile.readline(8192).decode(errors="replace").strip():
                    verb = line.upper()
                    if verb.startswith("EHLO"):
                        self.say("250-mail" + ("\r\n250 AUTH PLAIN" if secure else "\r\n250 STARTTLS"))
                    elif verb == "STARTTLS":
                        self.say("220 go")
                        self.connection = context.wrap_socket(self.connection, server_side=True)
                        self.rfile = self.connection.makefile("rb")
                        self.wfile = self.connection.makefile("wb", buffering=0)
                        secure = True
                    elif verb.startswith("AUTH PLAIN"):
                        given = base64.b64decode(line.split()[-1]).split(b"\0")[1:]
                        signed_in = secure and given == [world.USER.encode(), world.SECRET.encode()]
                        self.say("235 ok" if signed_in else "535 refused")
                    elif not signed_in and verb.split(":")[0] in ("MAIL FROM", "RCPT TO", "DATA"):
                        world.unauthenticated += 1
                        self.say("530 sign in first")
                    elif verb.startswith("RCPT TO"):
                        recipients.append(line.split("<")[1].split(">")[0].lower())
                        self.say("250 ok")
                    elif verb == "DATA":
                        self.say("354 go")
                        data = b""
                        while (part := self.rfile.readline(65536)) not in (b".\r\n", b""):
                            data += part[1:] if part.startswith(b"..") else part
                        message = email.message_from_bytes(data, policy=email.policy.default)
                        for address in recipients:
                            world.mailboxes.setdefault(address, []).append(message)
                        recipients = []
                        self.say("250 stored")
                    elif verb == "QUIT":
                        return self.say("221 bye")
                    else:
                        self.say("250 ok")

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Session)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def read(self, address: str, about: str = "") -> list[str]:
        """Readable text of this mailbox's messages that mention ``about``."""
        texts = [
            f"{message['Subject']}\n{message.get_body(('plain',)).get_content()}"
            for message in list(self.mailboxes.get(address, []))]
        return [text for text in texts if about in text]

    def wait(self, address: str, about: str, count: int = 1, seconds: float = 25) -> list[str]:
        until(lambda: len(self.read(address, about)) >= count, seconds)
        return self.read(address, about)


class Receiver:
    """HTTPS receiver that verifies signatures and keeps its own durable event ledger."""

    def __init__(self, certificate: Path):
        self.events: list[dict] = []
        self.attempts: list[str] = []
        self.invalid = 0
        self.answer = 202
        world = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                expected = "sha256=" + hmac.new(
                    SIGNING_KEY.encode(), self.headers["X-Grant-Timestamp"].encode() + b"." + body,
                    hashlib.sha256).hexdigest()
                if not hmac.compare_digest(expected, self.headers.get("X-Grant-Signature", "")):
                    world.invalid += 1
                event = json.loads(body)
                world.attempts.append(event["event_id"])
                if world.answer < 300 and event["event_id"] not in {e["event_id"] for e in world.events}:
                    world.events.append(event)
                self.send_response(world.answer)
                if world.answer == 302:
                    self.send_header("Location", world.url + "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"https://localhost:{self.server.server_port}/outcomes"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def states(self, request_id: str) -> list[str]:
        return [event["state"] for event in self.events if event.get("request_id") == request_id]


class Proxy:
    """A private nginx, configured as the install guide describes."""

    def __init__(self, directory: Path, certificate: Path, backend: int):
        self.port, self.directory = free_port(), directory / "nginx"
        self.directory.mkdir()
        self.config = self.directory / "nginx.conf"
        temporary = "\n".join(
            f"  {kind}_temp_path {self.directory}/{kind};"
            for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        self.config.write_text(f"""
pid {self.directory}/nginx.pid;
error_log {self.directory}/error.log;
events {{}}
http {{
  access_log off;
{temporary}
  server {{
    listen 127.0.0.1:{self.port} ssl;
    server_name localhost;
    ssl_certificate {certificate};
    ssl_certificate_key {certificate};
    client_max_body_size 1m;
    location / {{
      proxy_pass http://127.0.0.1:{backend};
      proxy_set_header Host $http_host;
      proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }}
  }}
}}
""")
        self.process = subprocess.Popen(
            [shutil.which("nginx") or "/usr/sbin/nginx", "-c", str(self.config),
             "-e", f"{self.directory}/error.log", "-g", "daemon off;"])
        self.origin = f"https://localhost:{self.port}"

    def stop(self) -> None:
        self.process.terminate()
        self.process.wait(10)


class Person:
    """One separate person: own network address, own cookies, own session."""

    next_address = 10

    def __init__(self, origin: str, authority: Path, token: str = ""):
        Person.next_address += 1
        self.address = f"127.0.0.{Person.next_address}"
        headers = {"origin": origin}
        if token:
            headers = {"authorization": "Bearer " + token}
        self.http = httpx.Client(
            base_url=origin, headers=headers, timeout=60, trust_env=False,
            transport=httpx.HTTPTransport(
                verify=ssl.create_default_context(cafile=str(authority)), local_address=self.address))

    def call(self, method: str, path: str, body: object = None, **options) -> httpx.Response:
        return self.http.request(method, "/api/v1" + path, json=body, **options)

    def get(self, path: str, **options) -> httpx.Response:
        return self.call("GET", path, **options)

    def post(self, path: str, body: object = None) -> httpx.Response:
        return self.call("POST", path, body)

    def sign_in(self, username: str, password: str = PASSWORD) -> httpx.Response:
        response = self.post("/auth/login", {"username": username, "password": password})
        if response.status_code == 200:
            self.http.headers["x-csrf-token"] = response.json()["csrf"]
        return response


def until(condition, seconds: float = 25) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.2)
    return bool(condition())


def fresh_code_window() -> None:
    """MFA enrollment accepts only the current code, so do not enter one about to expire."""
    until(lambda: time.time() % 30 < 20, 30)


def code(response: httpx.Response) -> str:
    try:
        return response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return ""


def decision_mail(text: str) -> tuple[str, dict[str, str]]:
    """The PIN and the three links of one mail, as its reader sees them."""
    pin = re.search(r"confirmation PIN: ([0-9]{4,6})", text).group(1)
    links = {
        choice: re.search(choice + r": https://\S+?/decision-intents/([\w-]+)", text).group(1)
        for choice in ("Approve", "Hold", "Deny")}
    return pin, links


def terminal(command: list, answers: list[str], **options) -> tuple[int, str]:
    """Run a command on a real terminal and type answers to its hidden prompts."""
    master, slave = pty.openpty()
    process = subprocess.Popen(
        ["setsid", "--ctty", "--wait", *map(str, command)],
        stdin=slave, stdout=slave, stderr=slave, **options)
    os.close(slave)
    output, waiting = "", list(answers)
    while True:
        ready, _, _ = select.select([master], [], [], 60)
        try:
            part = os.read(master, 4096).decode(errors="replace") if ready else ""
        except OSError:
            part = ""
        if not part:
            break
        output += part
        if waiting and part.rstrip(" ").endswith(":"):
            os.write(master, waiting.pop(0).encode() + b"\n")
    os.close(master)
    return process.wait(30), output
