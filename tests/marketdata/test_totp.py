import pytest

from svetrix_core.marketdata.totp import TotpError, totp

# RFC 6238 Appendix B test vectors for HMAC-SHA1. The shared secret is the ASCII string
# "12345678901234567890", whose base32 form is below. The RFC lists 8-digit codes.
SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_rfc6238_vectors(at, expected):
    assert totp(SECRET, at=at, digits=8) == expected


def test_six_digit_code_is_the_tail_of_the_eight_digit_code():
    assert totp(SECRET, at=59) == "287082"


def test_code_changes_each_30_second_step():
    assert totp(SECRET, at=60) != totp(SECRET, at=89 + 1)
    assert totp(SECRET, at=60) == totp(SECRET, at=89)


def test_whitespace_and_case_in_the_secret_are_ignored():
    assert totp("gezd gnbv gy3t qojq gezd gnbv gy3t qojq", at=59) == totp(SECRET, at=59)


@pytest.mark.parametrize("bad", ["", "   ", "not base32!"])
def test_invalid_secret_is_rejected(bad):
    with pytest.raises(TotpError):
        totp(bad, at=59)
