"""The sign-in code rules, against the RFC 6238 test vectors."""

import base64
from urllib.parse import parse_qs, urlparse

import pyotp
import pytest

from grant.totp import matching_step, new_recovery_codes, new_secret, provisioning_uri

RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize("moment, code", [
    (59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
    (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130"),
])
def test_rfc_6238_vectors(moment, code):
    assert matching_step(RFC_SECRET, code, now=moment, neighbours=0) == moment // 30


def test_one_neighbouring_step_is_accepted_and_no_more():
    now, codes = 1_800_000_015, pyotp.TOTP(RFC_SECRET)
    accepted = [shift for shift in range(-3, 4)
                if matching_step(RFC_SECRET, codes.at(now + shift * 30), now=now) is not None]
    assert accepted == [-1, 0, 1]
    assert matching_step(RFC_SECRET, codes.at(now - 30), now=now, neighbours=0) is None


def test_a_used_step_and_every_earlier_one_are_spent():
    now, codes = 1_800_000_015, pyotp.TOTP(RFC_SECRET)
    step = now // 30
    assert matching_step(RFC_SECRET, codes.at(now), now=now, used_step=step - 1) == step
    assert matching_step(RFC_SECRET, codes.at(now), now=now, used_step=step) is None
    assert matching_step(RFC_SECRET, codes.at(now - 30), now=now, used_step=step) is None


@pytest.mark.parametrize("code", ["", "12345", "1234567", "12345a", "١٢٣٤٥٦", " 87082", "287082\n"])
def test_anything_but_six_plain_digits_is_refused(code):
    assert matching_step(RFC_SECRET, code, now=59) is None


def test_new_material_is_random_and_readable_by_authenticator_apps():
    secret = new_secret()
    assert len(base64.b32decode(secret)) == 20 and secret != new_secret()
    address = urlparse(provisioning_uri(secret, issuer="DataRelay Grant", account="kim@corp.example"))
    query = parse_qs(address.query)
    assert (address.scheme, address.netloc) == ("otpauth", "totp")
    assert query["secret"] == [secret] and query["issuer"] == ["DataRelay Grant"]
    codes = new_recovery_codes()
    assert len(set(codes)) == 8 and all(len(code) == 24 and int(code, 16) >= 0 for code in codes)
