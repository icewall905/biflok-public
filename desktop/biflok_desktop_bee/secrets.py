"""The Biflok token, kept in the Secret Service — never in `config.toml` (06 §6.5, 04 §4.1).

One token, one slot: `keyring` service `biflok-desktop-bee`, user name `token`. `keyring` picks
whatever Secret Service the desktop runs (KWallet on KDE, GNOME Keyring elsewhere), so the token
is unlocked with the user's own wallet and never sits in a file this app writes.

What this module guarantees:

* The token is validated before it is stored or used: a value with whitespace or a control
  character is refused, because it would be injected into the `Authorization` header.
* `redact_token` / `redact_bearer` scrub a secret out of a line before anyone logs or raises it,
  and no message this module raises quotes the token — only the kind of failure.
* An unavailable keyring (no Secret Service, a locked wallet) is a `SecretsUnavailableError`
  with what to do about it, not a traceback from a D-Bus library.

The token is a plain `str` on purpose: it goes into an HTTP header and into nothing else.
"""

from __future__ import annotations

import re

import keyring
import keyring.errors

#: The `keyring` service name, i.e. which secret this is. Changing it orphans stored tokens.
SERVICE_NAME = "biflok-desktop-bee"

#: The `keyring` user-name slot. One token per app, so it is a constant.
TOKEN_USERNAME = "token"

#: What `redact_token` puts where a secret was.
REDACTED = "***"

#: `Bearer <anything>` in a header line, so a stale token is scrubbed too.
_BEARER = re.compile(r"(?i)(bearer\s+)\S+")


class SecretError(Exception):
    """The token cannot be used, or the keyring cannot be reached."""


class SecretsUnavailableError(SecretError):
    """There is no usable Secret Service: no backend, or a locked wallet."""


def validate_token(token: str) -> str:
    """Return `token` when it can go into an HTTP header, else raise `SecretError`.

    A header value may not contain whitespace or control characters; a token with them would
    either break the upgrade request or inject a second header. The raised message never quotes
    the token (06 §6.5).
    """
    if not isinstance(token, str):
        raise SecretError(f"the Biflok token must be a string, not {type(token).__name__}")
    if not token.strip():
        raise SecretError("the Biflok token is empty")
    if token != token.strip():
        raise SecretError("the Biflok token has surrounding whitespace")
    if any(character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F
           for character in token):
        raise SecretError("the Biflok token contains whitespace or a control character")
    return token


def redact_token(text: str, token: str | None) -> str:
    """`text` with every occurrence of `token` replaced by `***` (06 §6.5)."""
    if not token or not text:
        return text
    return text.replace(token, REDACTED)


def redact_bearer(text: str) -> str:
    """`text` with every `Bearer <value>` reduced to `Bearer ***`, known token or not."""
    if not text:
        return text
    return _BEARER.sub(r"\1" + REDACTED, text)


def redact(text: str, token: str | None = None) -> str:
    """Both scrubs, in the order that cannot leak: the known token, then any bearer value."""
    return redact_bearer(redact_token(text, token))


class TokenStore:
    """The token in the Secret Service: read it, write it, delete it.

    `backend` is the `keyring` module, or anything with `get_password`, `set_password` and
    `delete_password` (a fake in the tests, deliberately).
    """

    __slots__ = ("_backend", "_service", "_username")

    def __init__(
        self,
        backend: object | None = None,
        *,
        service: str = SERVICE_NAME,
        username: str = TOKEN_USERNAME,
    ) -> None:
        self._backend = keyring if backend is None else backend
        self._service = service
        self._username = username

    @property
    def backend_name(self) -> str:
        """The backend in use, for the settings window's diagnostics."""
        probe = getattr(self._backend, "get_keyring", None)
        if probe is None:
            return type(self._backend).__name__
        try:
            return str(probe().name)
        except Exception:  # noqa: BLE001 - diagnostics must never be the thing that fails
            return type(self._backend).__name__

    def get(self) -> str | None:
        """The stored token, or None when there is none."""
        try:
            value = self._backend.get_password(self._service, self._username)
        except Exception as error:  # noqa: BLE001 - every backend has its own exception types
            raise _unavailable("read the Biflok token", error) from None
        if not value:
            return None
        return value

    def set(self, token: str) -> None:
        """Store `token`, replacing any earlier one. Refuses a value a header cannot carry."""
        value = validate_token(token)
        try:
            self._backend.set_password(self._service, self._username, value)
        except Exception as error:  # noqa: BLE001 - see `get`
            # `from None`: a backend's own message is not trusted to be free of the token.
            raise _unavailable("store the Biflok token", error) from None

    def delete(self) -> bool:
        """Forget the token; False when there was none to forget."""
        try:
            self._backend.delete_password(self._service, self._username)
        except keyring.errors.PasswordDeleteError:
            return False
        except Exception as error:  # noqa: BLE001 - see `get`
            raise _unavailable("delete the Biflok token", error) from None
        return True

    def __repr__(self) -> str:
        # No token exists on this object, and `backend_name` is deliberately not called: a
        # repr must not be the thing that unlocks (or wakes) a wallet.
        return f"TokenStore({self._service!r}, {self._username!r})"


def _unavailable(action: str, error: BaseException) -> SecretsUnavailableError:
    """Why the keyring could not `action`, and what to do; the type only, never a message."""
    kind = type(error).__name__
    if isinstance(error, (keyring.errors.NoKeyringError, keyring.errors.InitError)):
        return SecretsUnavailableError(
            f"cannot {action}: no Secret Service backend is available ({kind}). Install and "
            "start a keyring (KWallet on KDE, GNOME Keyring elsewhere) and try again."
        )
    if isinstance(error, keyring.errors.KeyringLocked):
        return SecretsUnavailableError(
            f"cannot {action}: the keyring is locked ({kind}). Unlock the wallet and try again."
        )
    return SecretsUnavailableError(
        f"cannot {action}: the Secret Service did not answer ({kind}). Check that the keyring "
        "is running and unlocked."
    )


def token_store() -> TokenStore:
    """The process's token store, over the real `keyring`."""
    return TokenStore()


def get_token() -> str | None:
    """The stored Biflok token, or None when the user has not entered one."""
    return TokenStore().get()


def set_token(token: str) -> None:
    """Store the Biflok token in the Secret Service."""
    TokenStore().set(token)


def delete_token() -> bool:
    """Forget the Biflok token; False when there was none."""
    return TokenStore().delete()


__all__ = [
    "REDACTED",
    "SERVICE_NAME",
    "TOKEN_USERNAME",
    "SecretError",
    "SecretsUnavailableError",
    "TokenStore",
    "delete_token",
    "get_token",
    "redact",
    "redact_bearer",
    "redact_token",
    "set_token",
    "token_store",
    "validate_token",
]
