"""Installation-owned settings. Secrets never belong in Git or public projections."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet


@dataclass(frozen=True)
class Settings:
    database: Path
    encryption_key: str = field(repr=False)
    public_url: str = "https://grant.invalid"
    dev_mode: bool = False
    callback_urls: tuple[str, ...] = ()
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = field(default="", repr=False)
    smtp_from: str = "grant@localhost"
    smtp_starttls: bool = True
    worker_enabled: bool = True
    session_seconds: int = 28800
    max_body_bytes: int = 65536
    max_delivery_attempts: int = 5
    decision_link_ttl_seconds: int = 604800  # seven days; bounded by request deadline
    decision_verification_default: str = "EMAIL_PIN"
    decision_pin_digits: int = 4  # Per-installation issuance policy; historical codes remain valid.
    # True only if the reverse proxy itself sets the last X-Forwarded-For entry.
    trust_proxy_client_address: bool = False
    # Loopback port for the reverse proxy; 0 uses the port of public_url, or 8794.
    listen_port: int = 0
    web_root: Path = Path(__file__).resolve().parents[1] / "web/dist"

    def __post_init__(self) -> None:
        Fernet(self.encryption_key.encode())
        parsed = urlsplit(self.public_url)
        if (
            not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("public_url must be an origin without credentials")
        if parsed.path not in ("", "/"):
            raise ValueError("public_url must not have a path")
        if parsed.scheme != "https" and not (
            self.dev_mode
            and parsed.scheme == "http"
            and parsed.hostname in ("localhost", "127.0.0.1", "::1", "testserver")
        ):
            raise ValueError("HTTPS required outside explicit loopback development")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("public_url has an invalid port") from exc
        if port == 0:
            raise ValueError("public_url has an invalid port")
        if not 1 <= self.smtp_port <= 65535:
            raise ValueError("smtp_port outside supported bounds")
        if any(c in self.smtp_host + self.smtp_from for c in "\r\n\x00"):
            raise ValueError("Invalid SMTP header or hostname")
        from .verification_policy import MODES

        if self.decision_verification_default not in MODES:
            raise ValueError("Invalid decision_verification_default")
        if type(self.decision_pin_digits) is not int or self.decision_pin_digits not in (4, 6):
            raise ValueError("decision_pin_digits must be 4 or 6")
        if type(self.trust_proxy_client_address) is not bool:
            raise ValueError("trust_proxy_client_address must be true or false")
        if type(self.listen_port) is not int or not 0 <= self.listen_port <= 65535:
            raise ValueError("listen_port outside supported bounds")
        if not 300 <= self.decision_link_ttl_seconds <= 2592000:
            raise ValueError("decision_link_ttl_seconds outside supported bounds")
        if not 1 <= self.max_delivery_attempts <= 20:
            raise ValueError("max_delivery_attempts must be between 1 and 20")
        if not 1024 <= self.max_body_bytes <= 1048576:
            raise ValueError("max_body_bytes must be between 1 KiB and 1 MiB")
        if self.session_seconds < 60 or self.session_seconds > 86400:
            raise ValueError("session_seconds outside supported bounds")
        if (
            not self.smtp_starttls
            and self.smtp_host
            and not (self.dev_mode and self.smtp_host in ("localhost", "127.0.0.1", "::1"))
        ):
            raise ValueError("SMTP TLS required outside explicit loopback development")

    @property
    def origin(self) -> str:
        return self.public_url.rstrip("/")

    @property
    def loopback_port(self) -> int:
        return self.listen_port or urlsplit(self.public_url).port or 8794

    @property
    def cipher(self) -> Fernet:
        return Fernet(self.encryption_key.encode())

    def seal(self, value: object) -> str:
        return self.cipher.encrypt(json.dumps(value, ensure_ascii=False).encode()).decode()

    def unseal(self, value: str) -> object:
        return json.loads(self.cipher.decrypt(value.encode()))

    @classmethod
    def load(cls, filename: str | Path) -> Settings:
        path = Path(filename)
        if path.stat().st_mode & 0o077:
            raise ValueError("configuration with secrets must be owner-readable only (0600)")
        data = json.loads(path.read_text())
        # Keep the final configured path component visible to database safety
        # guards instead of resolving and silently following a symlink here.
        data["database"] = Path(os.path.abspath(Path(data["database"]).expanduser()))
        data["web_root"] = (
            Path(data.get("web_root", Path(__file__).resolve().parents[1] / "web/dist"))
            .expanduser()
            .resolve()
        )
        data["callback_urls"] = tuple(data.get("callback_urls", []))
        return cls(**data)


def private_file(path: Path) -> None:
    """Tighten files created by this application, never system/user credentials."""
    os.chmod(path, 0o600)
