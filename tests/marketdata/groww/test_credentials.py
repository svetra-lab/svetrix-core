import os

import pytest

from svetrix_core.marketdata.groww.credentials import (
    API_KEY_FILE,
    TOTP_SECRET_FILE,
    CredentialError,
    load_credentials,
)


def make(tmp_path, key="k-value", secret="S-VALUE", mode=0o600, dir_mode=0o700):
    tmp_path.chmod(dir_mode)
    for name, value in ((API_KEY_FILE, key), (TOTP_SECRET_FILE, secret)):
        p = tmp_path / name
        p.write_text(value + "\n")
        p.chmod(mode)
    return tmp_path


def test_loads_both_values_and_strips_whitespace(tmp_path):
    creds = load_credentials(make(tmp_path))
    assert (creds.api_key, creds.totp_secret) == ("k-value", "S-VALUE")


def test_repr_never_shows_the_values(tmp_path):
    creds = load_credentials(make(tmp_path, key="topsecretkey", secret="topsecretsecret"))
    assert "topsecret" not in repr(creds) and "topsecret" not in str(creds)


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o660, 0o604])
def test_files_readable_by_others_are_refused(tmp_path, mode):
    with pytest.raises(CredentialError, match="readable by other users"):
        load_credentials(make(tmp_path, mode=mode))


def test_open_folder_is_refused(tmp_path):
    with pytest.raises(CredentialError, match="accessible by other users"):
        load_credentials(make(tmp_path, dir_mode=0o755))


def test_missing_file_and_missing_folder(tmp_path):
    base = make(tmp_path)
    os.remove(base / TOTP_SECRET_FILE)
    with pytest.raises(CredentialError, match="not found"):
        load_credentials(base)
    with pytest.raises(CredentialError, match="folder not found"):
        load_credentials(tmp_path / "nope")


def test_empty_file_is_refused(tmp_path):
    with pytest.raises(CredentialError, match="empty"):
        load_credentials(make(tmp_path, key="   "))


def test_symlinked_credential_is_refused(tmp_path):
    base = make(tmp_path)
    real = base / "real"
    real.write_text("x\n")
    real.chmod(0o600)
    (base / TOTP_SECRET_FILE).unlink()
    (base / TOTP_SECRET_FILE).symlink_to(real)
    with pytest.raises(CredentialError):
        load_credentials(base)
