"""Outcomes reach receivers whose certificate comes from an operator-installed CA.

On-premises receivers rarely have a public certificate. Grant must use the
host's trust store for callbacks, as it already does for mail, and must still
refuse a receiver that this store does not trust.
"""

import datetime
import ipaddress
import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from grant.client import GrantClient
from grant.config import Settings
from grant.transport import send_webhook


@pytest.fixture
def receiver(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Isolated private CA")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName(
            [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256()))
    pem = tmp_path / "receiver.pem"
    pem.write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
    received = []

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            received.append(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        do_GET = do_POST = answer

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{server.server_port}", pem, received
    server.shutdown()
    server.server_close()


def deliver(origin: str) -> None:
    url = origin + "/outcomes"
    settings = Settings(
        database=Path("unused.sqlite"), encryption_key=Fernet.generate_key().decode(),
        public_url="https://grant.example.test", callback_urls=(url,))
    send_webhook(settings, {"url": url}, json.dumps({"event_id": "one"}), "one")


def test_callback_uses_the_host_trust_store(receiver, monkeypatch):
    origin, authority, received = receiver
    with pytest.raises(httpx.ConnectError):
        deliver(origin)
    assert received == []
    monkeypatch.setenv("SSL_CERT_FILE", str(authority))
    deliver(origin)
    assert json.loads(received[0]) == {"event_id": "one"}


def test_client_reaches_a_grant_behind_a_private_certificate(receiver, monkeypatch):
    origin, authority, _received = receiver
    monkeypatch.setenv("SSL_CERT_FILE", str(authority))
    with GrantClient(origin, "token") as client:
        assert client._call("GET", "/requests/one") == {}
