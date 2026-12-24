"""DB-16: the token lives in the Secret Service and nowhere else (06 §6.5, 04 §4.1).

The keyring is faked two ways: a backend that keeps passwords in a dict (the round-trip tests)
and backends that fail the way a real one does — no Secret Service at all, a locked wallet, a
D-Bus library that raises something unexpected. Every message is checked to be free of the token,
because a failure path is exactly where a secret tends to end up in a log.
"""

from __future__ import annotations

import dataclasses

import keyring
import keyring.backends.fail
import keyring.errors
import pytest

from biflok_desktop_bee import config as config_module
from biflok_desktop_bee.secrets import (
    SERVICE_NAME,
    TOKEN_USERNAME,
    SecretError,
    SecretsUnavailableError,
    TokenStore,
    delete_token,
    get_token,
    redact,
    redact_bearer,
    redact_token,
    set_token,
    validate_token,
)

#: A token shaped like the real ones (`rtn_…`), distinctive enough to grep a log for.
TOKEN = "rtn_DB16-secret-token-5a1e2c"


class FakeKeyring(keyring.backend.KeyringBackend):
    """An in-memory Secret Service: what a healthy KWallet looks like, minus the wallet."""

    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.passwords: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.passwords.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.passwords[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.passwords:
            raise keyring.errors.PasswordDeleteError("not found")
        del self.passwords[(service, username)]


class LockedKeyring(FakeKeyring):
    """A wallet that exists but is locked: every call raises `KeyringLocked`."""

    def get_password(self, service: str, username: str) -> str | None:
        raise keyring.errors.KeyringLocked("the wallet is locked")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise keyring.errors.KeyringLocked("the wallet is locked")


class BrokenKeyring(FakeKeyring):
    """A backend that fails with something that is not a keyring error at all."""

    def set_password(self, service: str, username: str, password: str) -> None:
        raise OSError("the session bus went away")


@pytest.fixture(autouse=True)
def restore_keyring():
    """Put the process's keyring backend back after every test, without probing the real one."""
    original = keyring.core._keyring_backend  # the only way to undo a swap, and no backend is probed
    yield
    keyring.core._keyring_backend = original


@pytest.fixture
def fake_keyring():
    """Install a working fake backend as `keyring`'s default."""
    backend = FakeKeyring()
    keyring.set_keyring(backend)
    return backend


def test_the_token_round_trips_through_the_keyring(fake_keyring):
    assert get_token() is None  # nothing stored yet

    set_token(TOKEN)

    assert get_token() == TOKEN
    assert fake_keyring.passwords == {(SERVICE_NAME, TOKEN_USERNAME): TOKEN}


def test_the_token_replaces_an_earlier_one(fake_keyring):
    set_token(TOKEN)
    set_token("rtn_second-token")

    assert get_token() == "rtn_second-token"
    assert len(fake_keyring.passwords) == 1


def test_delete_forgets_the_token_and_is_safe_twice(fake_keyring):
    set_token(TOKEN)

    assert delete_token() is True
    assert get_token() is None
    assert delete_token() is False  # nothing left to delete, which is not an error


def test_a_store_can_be_given_its_own_backend():
    backend = FakeKeyring()
    store = TokenStore(backend)

    store.set(TOKEN)

    assert store.get() == TOKEN
    assert store.delete() is True
    assert backend.passwords == {}


def test_the_service_and_username_are_stable():
    # Changing either orphans every stored token, so they are pinned here.
    assert SERVICE_NAME == "biflok-desktop-bee"
    assert TOKEN_USERNAME == "token"


def test_an_unavailable_keyring_says_what_to_do_and_never_quotes_the_token():
    keyring.set_keyring(keyring.backends.fail.Keyring())

    with pytest.raises(SecretsUnavailableError) as reading:
        get_token()
    with pytest.raises(SecretsUnavailableError) as writing:
        set_token(TOKEN)

    for raised in (reading, writing):
        message = str(raised.value)
        assert "Secret Service" in message and "Install" in message
        assert TOKEN not in message
    assert isinstance(reading.value, SecretError)


def test_a_locked_wallet_is_reported_as_locked():
    keyring.set_keyring(LockedKeyring())

    with pytest.raises(SecretsUnavailableError, match="locked"):
        set_token(TOKEN)
    with pytest.raises(SecretsUnavailableError, match="Unlock the wallet"):
        get_token()


def test_a_backend_that_explodes_is_reported_by_its_type_alone():
    keyring.set_keyring(BrokenKeyring())

    with pytest.raises(SecretsUnavailableError) as raised:
        set_token(TOKEN)

    # The kind of failure is useful; the backend's own message is not trusted to be clean.
    assert "OSError" in str(raised.value)
    assert "session bus went away" not in str(raised.value)
    assert TOKEN not in str(raised.value)
    assert raised.value.__cause__ is None


@pytest.mark.parametrize("bad", ["", "   ", f" {TOKEN}", f"{TOKEN}\n", "rtn_ok\r\nX-Evil: 1",
                                 f"{TOKEN} two"])
def test_a_token_a_http_header_cannot_carry_is_refused(bad):
    with pytest.raises(SecretError) as raised:
        validate_token(bad)

    assert TOKEN not in str(raised.value)
    assert "X-Evil" not in str(raised.value)


def test_a_stored_token_is_validated_before_a_backend_sees_it():
    backend = FakeKeyring()
    store = TokenStore(backend)

    with pytest.raises(SecretError):
        store.set("rtn_with a space")

    assert backend.passwords == {}


def test_the_token_is_not_written_to_the_config_or_the_data_directory(fake_keyring, tmp_path):
    set_token(TOKEN)

    assert get_token() == TOKEN
    assert config_module.config_path().parent == tmp_path / "config"
    assert not config_module.config_path().exists()
    for directory in (config_module.config_path().parent, config_module.data_dir()):
        for path in directory.rglob("*") if directory.exists() else ():
            if path.is_file():
                assert TOKEN.encode() not in path.read_bytes()


def test_a_failed_store_leaves_no_token_in_the_config_file(tmp_path):
    keyring.set_keyring(keyring.backends.fail.Keyring())

    with pytest.raises(SecretsUnavailableError):
        set_token(TOKEN)

    assert not (tmp_path / "config" / "config.toml").exists()
    with pytest.raises(SecretsUnavailableError):  # and nothing was stored either
        get_token()


def test_the_redaction_helpers_cover_a_known_token_and_a_stray_bearer_value():
    assert redact_token(f"Authorization: Bearer {TOKEN}", TOKEN) == "Authorization: Bearer ***"
    assert redact_token("nothing to hide", TOKEN) == "nothing to hide"
    assert redact_token("text", None) == "text"
    # A stale token (a rotated one, say) is still scrubbed: any bearer value goes.
    assert redact_bearer("Authorization: Bearer rtn_old-one") == "Authorization: Bearer ***"
    assert redact_bearer("no header here") == "no header here"
    assert redact(f"Bearer {TOKEN} and {TOKEN}", TOKEN) == "Bearer *** and ***"


def test_no_repr_of_the_store_carries_a_token(fake_keyring):
    store = TokenStore()

    assert repr(store) == f"TokenStore({SERVICE_NAME!r}, {TOKEN_USERNAME!r})"
    store.set(TOKEN)
    assert TOKEN not in repr(store)
    # The backend is named on demand, for the settings window's diagnostics.
    assert "FakeKeyring" in store.backend_name


def test_the_settings_hold_no_field_for_the_token():
    # 06 §6.5: the token is not configurable in the file, only storable in the Secret Service.
    assert not any("token" in key or "secret" in key for key in config_module._KNOWN_KEYS)
    fields = {field.name for field in dataclasses.fields(config_module.Config)}
    assert not any("token" in name or "secret" in name for name in fields)
