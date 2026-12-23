"""Sign-in codes from an authenticator app (RFC 6238: SHA-1, 6 digits, 30 seconds).

Nothing here stores or issues anything. The caller saves the returned step in the
same transaction that admits the session, so that a code works only once.
"""

import re
import secrets
import time

import pyotp

STEP_SECONDS = 30


def new_secret() -> str:
    return pyotp.random_base32(32)  # 160 bits


def provisioning_uri(secret: str, *, issuer: str, account: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=account, issuer_name=issuer)


def matching_step(
    secret: str, code: str, *, now: float | None = None, used_step: int = -1, neighbours: int = 1
) -> int | None:
    """The step that this code belongs to, or None. Steps up to used_step are spent."""
    if not re.fullmatch(r"[0-9]{6}", code, re.ASCII):
        return None
    current = int((time.time() if now is None else now) // STEP_SECONDS)
    found = None
    for step in range(max(0, current - neighbours), current + neighbours + 1):
        same = secrets.compare_digest(pyotp.HOTP(secret).at(step), code)
        if same and step > used_step and found is None:
            found = step
    return found


def new_recovery_codes(count: int = 8) -> list[str]:
    return [secrets.token_hex(12) for _ in range(count)]
