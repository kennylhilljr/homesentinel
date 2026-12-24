"""The credential key and certificates live with the database, not beside the code."""

import os
import sys

import pytest
from cryptography.fernet import Fernet

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import paths  # noqa: E402
import utils  # noqa: E402


@pytest.fixture
def folders(tmp_path, monkeypatch):
    code, data = tmp_path / "code", tmp_path / "data"
    code.mkdir()
    data.mkdir()
    monkeypatch.setattr(paths, "CODE_DIR", str(code))
    monkeypatch.setenv("DB_PATH", str(data / "homesentinel.db"))
    monkeypatch.delenv("CREDENTIAL_KEY", raising=False)
    return code, data


def test_without_db_path_state_stays_beside_the_code(folders, monkeypatch):
    code, _ = folders
    monkeypatch.delenv("DB_PATH")
    assert paths.state_path(".credential_key") == str(code / ".credential_key")


def test_new_key_is_created_private_in_the_data_folder(folders):
    code, data = folders
    utils._get_cipher()
    assert (data / ".credential_key").stat().st_mode & 0o777 == 0o600
    assert not (code / ".credential_key").exists()


def test_existing_key_beside_the_code_is_carried_over(folders):
    code, data = folders
    key = Fernet.generate_key()
    (code / ".credential_key").write_bytes(key)
    secret = utils._get_cipher().encrypt(b"value")
    assert (data / ".credential_key").read_bytes() == key
    assert (code / ".credential_key").read_bytes() == key  # kept for a rollback
    assert Fernet(key).decrypt(secret) == b"value"


def test_key_in_the_data_folder_is_never_overwritten(folders):
    code, data = folders
    mine, other = Fernet.generate_key(), Fernet.generate_key()
    (data / ".credential_key").write_bytes(mine)
    (code / ".credential_key").write_bytes(other)
    utils._get_cipher()
    assert (data / ".credential_key").read_bytes() == mine


def test_server_looks_for_certificates_in_the_data_folder(folders, monkeypatch):
    import main

    code, data = folders
    (code / "certs").mkdir()
    (code / "certs" / "cert.pem").write_text("cert")
    (code / "certs" / "key.pem").write_text("key")
    calls = []
    monkeypatch.delenv("HOMESENTINEL_UI_PORT", raising=False)
    monkeypatch.setattr(
        main.uvicorn, "run", lambda *args, **kwargs: calls.append(kwargs)
    )
    monkeypatch.setattr(main.signal, "signal", lambda *args: None)

    main.run_server()

    assert calls[0]["ssl_certfile"] == str(data / "certs" / "cert.pem")
    assert calls[0]["ssl_keyfile"] == str(data / "certs" / "key.pem")
