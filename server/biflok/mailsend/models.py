"""The shapes the mail client and the sending pipeline pass around (MC-02).

Every model follows ``mail-client-plan/02-data-and-api.md`` §2.3 and is ``extra="forbid"``:
an unknown field is a caller's mistake, not something to drop. The write models
(:class:`SendRequest`, :class:`AskPostmasterRequest`) carry the per-kind rules and the
limits of 02 §2.3 as validators, so an invalid request is refused at the model boundary
with a 422 before any code acts on it. The read models describe what the endpoints answer.

Two rules hold across every model (03 §3.6):

- Address fields parse to **plain addresses**: ``"Display Name <addr@example.com>"``
  normalises to ``"addr@example.com"`` and anything that does not parse as exactly one
  address is refused, so a recipient list can never smuggle in a second address or a
  header line.
- CR and LF are refused in every string field that could reach a header, an address or an
  IMAP command later — subjects, addresses, folder names, message ids. The free-text
  fields where a newline is legitimate content (``text``, ``quoted``, ``instruction``,
  ``signature``, ``body_excerpt``) keep theirs: a mail body is made of lines.

Judgement calls, noted for the tickets that build on these shapes:

- ``MessageSummary.to`` and ``MessageDetail.to``/``cc`` keep the original header text: a
  To or Cc header may name several addresses, so one plain address is not sensible there.
  ``from``/``reply_to``/``from_addr`` are single-address headers and do parse to plain
  addresses; a read model refuses an unparseable original header, so the API layer
  (MC-12) degrades one weird message to ``None`` rather than failing a whole list.
- :class:`SentMail` mirrors the ``mail_sent`` columns of 02 §2.1 (migration 0074) except
  ``person_key``, which no endpoint exposes (D9: only the caller's own rows are listed).
  ``text`` carries the body sent on the 201 answers (02 §2.3: ask-postmaster answers
  "with the text sent"; 03 §3.4 step 9); a ``GET /sent`` row keeps only ``body_excerpt``,
  so ``text`` is ``None`` there. The agent-API variant that omits ``body_excerpt`` and
  ``instruction`` is a later ticket.
"""

from __future__ import annotations

from email.utils import parseaddr
from typing import Annotated, Literal, get_args

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

# --- Limits (02 §2.3, 02 §2.2, 03 §3.1) -----------------------------------------------------

MAX_ADDRESSES = 20
MAX_TEXT_CHARS = 20_000
MAX_SUBJECT_CHARS = 300
MAX_INSTRUCTION_CHARS = 1_000
MAX_SIGNATURE_CHARS = 500
MAX_EXCERPT_CHARS = 2_000
MAX_FOLDER_CHARS = 255
MAX_LABEL_CHARS = 80
MAX_ADDRESS_CHARS = 255

# --- Error codes and the messages people are shown (03 §3.7, verbatim) -----------------------

ERROR_MESSAGES: dict[str, str] = {
    "send_disabled": "Sending mail is switched off on this server.",
    "smtp_not_configured": (
        "This account has no outgoing mail server. Add it under Settings → Accounts."
    ),
    "rate_limited": "You have sent a lot of mail in a short time. Try again later.",
    "no_reply_address": "This mail has no address to reply to.",
    "compose_failed": "Postmaster could not write that reply. Nothing was sent.",
    "smtp_auth_failed": "The mail server refused the login.",
    "smtp_refused_recipient": "The mail server refused one of the addresses.",
    "smtp_unreachable": "The mail server could not send this message.",
    "smtp_timeout": "The mail server could not send this message.",
    "smtp_tls_failed": "The mail server could not send this message.",
    "smtp_rejected": "The mail server could not send this message.",
    "original_gone": "That mail is no longer in the mailbox.",
}
# The four transport failures share one message, as 03 §3.7's table says.
ErrorCode = Literal[
    "send_disabled",
    "smtp_not_configured",
    "rate_limited",
    "no_reply_address",
    "compose_failed",
    "smtp_auth_failed",
    "smtp_refused_recipient",
    "smtp_unreachable",
    "smtp_timeout",
    "smtp_tls_failed",
    "smtp_rejected",
    "original_gone",
]
assert get_args(ErrorCode) == tuple(ERROR_MESSAGES), "ErrorCode must list exactly ERROR_MESSAGES"

# --- Closed sets (02 §2.1 CHECKs, 02 §2.3) ---------------------------------------------------

SendKind = Literal["reply", "reply_all", "forward", "new"]
SendOrigin = Literal["console", "android", "matrix", "chat", "voice"]
ComposedBy = Literal["person", "postmaster"]
SentStatus = Literal["sent", "failed", "refused"]
FolderSpecial = Literal["inbox", "sent", "drafts", "trash", "junk", "archive"]
CacheMonths = Literal[3, 6, 12, 24]

# --- Scalars with the plan's bounds ----------------------------------------------------------

PositiveId = Annotated[int, Field(ge=1)]


def _single_line(value: str) -> str:
    """Refuse CR and LF: no value here may reach a header or an IMAP command with a break."""
    if "\r" in value or "\n" in value:
        raise ValueError("must not contain CR or LF")
    return value


SingleLine = Annotated[str, AfterValidator(_single_line)]


def _plain_address(value: str) -> str:
    """Normalise one address field to its plain addr-spec (02 §2.3, 03 §3.2).

    ``"Display Name <addr@example.com>"`` becomes ``"addr@example.com"``. Anything that is
    not exactly one address — several addresses, a bare word, an empty local part or domain,
    CR/LF — is refused, so no recipient field can carry a header line in (03 §3.6).
    """
    if "\r" in value or "\n" in value:
        raise ValueError("an address must not contain CR or LF")
    candidate = value.strip()
    if not candidate:
        raise ValueError("an address must not be blank")
    _name, addr = parseaddr(candidate)
    if (
        not addr
        or addr.count("@") != 1
        or addr.startswith("@")
        or addr.endswith("@")
        or any(character.isspace() for character in addr)
        or any(character in addr for character in ",;<>")
    ):
        raise ValueError("must be one plain address, like name@example.com")
    return addr


PlainAddress = Annotated[str, AfterValidator(_plain_address)]

# A folder name is not stripped: IMAP names may carry significant spaces ("Sent Items").
FolderName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=MAX_FOLDER_CHARS),
    AfterValidator(_single_line),
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Write models ----------------------------------------------------------------------------


class SendRequest(_Model):
    """The body of ``POST /accounts/{id}/send`` (02 §2.3).

    The per-kind rules are validators, so a broken request is refused before any code acts
    on it: a ``reply``/``reply_all`` names the original (``uid`` + ``folder``) and takes
    **no** ``to``/``cc``/``bcc`` — the server computes the recipients from the original
    (D4, 03 §3.2); a ``forward`` names the original and needs at least one ``to`` address;
    a ``new`` mail needs at least one ``to`` address and a subject. Across every kind: at
    most ``MAX_ADDRESSES`` addresses in ``to``+``cc``+``bcc`` together, ``text`` at most
    ``MAX_TEXT_CHARS`` chars and ``subject`` at most ``MAX_SUBJECT_CHARS`` chars. ``text``
    is the body and keeps its newlines; every header-bound field refuses CR/LF.
    """

    kind: SendKind
    folder: FolderName | None = None
    uid: int | None = Field(default=None, ge=1)
    to: list[PlainAddress] | None = None
    cc: list[PlainAddress] | None = None
    bcc: list[PlainAddress] | None = None
    subject: SingleLine | None = Field(default=None, max_length=MAX_SUBJECT_CHARS)
    text: str = Field(max_length=MAX_TEXT_CHARS)

    @model_validator(mode="after")
    def check_per_kind_rules(self):
        """The per-kind rules of 02 §2.3 and the combined address limit."""
        if self.kind in ("reply", "reply_all"):
            if self.uid is None or self.folder is None:
                raise ValueError(
                    f"a {self.kind} names the original mail: uid and folder are required"
                )
            if self.to or self.cc or self.bcc:
                raise ValueError(
                    "a reply takes no to, cc or bcc: the server chooses the recipients"
                )
        elif self.kind == "forward":
            if self.uid is None or self.folder is None:
                raise ValueError("a forward names the original mail: uid and folder are required")
            if not self.to:
                raise ValueError("a forward needs at least one to address")
        else:
            if not self.to:
                raise ValueError("a new mail needs at least one to address")
            if self.subject is None or not self.subject.strip():
                raise ValueError("a new mail needs a subject")
        addresses = len(self.to or ()) + len(self.cc or ()) + len(self.bcc or ())
        if addresses > MAX_ADDRESSES:
            raise ValueError(
                f"at most {MAX_ADDRESSES} addresses in total across to, cc and bcc"
            )
        return self


class AskPostmasterRequest(_Model):
    """The body of ``POST /accounts/{id}/messages/{uid}/ask-postmaster`` (02 §2.3).

    The uid comes from the path; the body names the folder, the person's instruction for
    the composer (03 §3.1: at most ``MAX_INSTRUCTION_CHARS`` chars) and whether to reply
    all. The instruction is prompt input, not a header, so it keeps its newlines.
    """

    folder: FolderName
    instruction: str = Field(max_length=MAX_INSTRUCTION_CHARS)
    reply_all: bool = False


# --- Read models -----------------------------------------------------------------------------


class MailAccountSummary(_Model):
    """One account of ``GET /accounts`` (02 §2.3): the caller's own imap accounts.

    ``address`` is the account's ``from_address``, else its username (D1) — a username need
    not be an address, so it is held to one line rather than parsed. Never the secret.
    """

    id: PositiveId
    label: SingleLine = Field(max_length=MAX_LABEL_CHARS)
    address: SingleLine = Field(max_length=MAX_ADDRESS_CHARS)
    can_send: bool
    # Empty means "discover the Sent folder" (02 §2.2), so no min_length here.
    sent_folder: SingleLine | None = Field(default=None, max_length=MAX_FOLDER_CHARS)


class FolderEntry(_Model):
    """One folder of ``GET /accounts/{id}/folders`` (02 §2.3); ``special`` is SPECIAL-USE."""

    name: FolderName
    display: SingleLine = Field(max_length=MAX_FOLDER_CHARS)
    special: FolderSpecial | None = None


class MessageTriage(_Model):
    """The triage overlay of a message (02 §2.3): the mail-triage item that classified it.

    ``decision`` is the item's computed decision (``mailtriage``'s ``ItemDecision``).
    """

    item_id: PositiveId
    decision: SingleLine = Field(max_length=32)
    important: bool | None = None


class AttachmentEntry(_Model):
    """One attachment listed on a message (02 §2.3); its bytes come from the attachment route."""

    index: int = Field(ge=0)
    filename: SingleLine | None = None
    size: int = Field(ge=0)
    content_type: SingleLine | None = None


class MessageSummary(_Model):
    """One row of ``GET /accounts/{id}/messages`` (02 §2.3), newest first.

    ``from_addr`` parses to a plain address; ``to`` keeps the original To header text
    because it may name several addresses. ``date`` is the Date header text as ``mail.py``
    returns it. Reading never marks the message read.
    """

    uid: PositiveId
    folder: FolderName
    date: SingleLine | None = None
    from_name: SingleLine | None = None
    from_addr: PlainAddress | None = None
    to: SingleLine | None = None
    subject: SingleLine | None = None
    unread: bool = False
    has_attachments: bool = False
    triage: MessageTriage | None = None


class MessageDetail(_Model):
    """One message of ``GET /accounts/{id}/messages/{uid}`` (02 §2.3); reading uses PEEK.

    ``from`` and ``reply_to`` are single-address headers and parse to plain addresses;
    ``to`` and ``cc`` keep the original header text (they may name several addresses).
    ``text`` is the body and keeps its newlines.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    uid: PositiveId
    folder: FolderName
    uidvalidity: int | None = Field(default=None, ge=1)
    message_id: SingleLine | None = None
    date: SingleLine | None = None
    from_: PlainAddress | None = Field(default=None, alias="from")
    reply_to: PlainAddress | None = None
    to: SingleLine | None = None
    cc: SingleLine | None = None
    subject: SingleLine | None = None
    text: str = ""
    text_truncated: bool = False
    attachments: list[AttachmentEntry] = Field(default_factory=list)
    unread: bool = False
    triage: MessageTriage | None = None


class ReplyPreview(_Model):
    """``GET …/reply-preview`` (02 §2.3): the server-chosen recipients of a reply (D4).

    ``to`` and ``cc`` are plain addresses the code computed from the original (03 §3.2),
    shown read-only in the compose form. ``subject`` is header-bound and refuses CR/LF;
    ``quoted`` is the original quoted below the text — body content, newlines kept.
    """

    to: list[PlainAddress] = Field(default_factory=list)
    cc: list[PlainAddress] = Field(default_factory=list)
    subject: SingleLine | None = None
    quoted: str | None = None


class MailPreferences(_Model):
    """``GET``/``PUT /preferences`` (02 §2.3): the ``mail_signature`` of 02 §2.2.

    A signature is body text the composer appends, so it keeps its newlines.
    """

    signature: str | None = Field(default=None, max_length=MAX_SIGNATURE_CHARS)


class MailCacheSettings(_Model):
    """``GET``/``PUT /cache``: how many months of mail the local cache keeps (3, 6, 12 or 24).

    The model is strict so a string or boolean can never be coerced into a month choice;
    the server stores the chosen number under ``person_preferences.mail_cache_months``.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    months: CacheMonths

    @model_validator(mode="before")
    @classmethod
    def _strict_choice(cls, data: object) -> object:
        # Literal with strict=True still equates 3.0 with 3; a real int choice is required.
        if isinstance(data, dict) and "months" in data:
            value = data["months"]
            if isinstance(value, bool) or not isinstance(value, int) \
                    or value not in get_args(CacheMonths):
                raise ValueError("months must be one of 3, 6, 12 or 24")
        return data


class SentMail(_Model):
    """One mail Biflok sent: the 201 answer of ``POST /send`` and ask-postmaster, a ``GET /sent`` row.

    The fields mirror the ``mail_sent`` columns of 02 §2.1 (migration 0074) except
    ``person_key``, which no endpoint exposes (D9). ``to_addrs``, ``cc_addrs`` and
    ``bcc_addrs`` hold plain addresses — the ones the code chose for a reply (D4) or the
    person typed — never addresses taken from mail content or model output. ``text``
    carries the body sent on the 201 answers (03 §3.4 step 9); a ``GET /sent`` row keeps
    only ``body_excerpt``, so ``text`` is ``None`` there. ``error`` is a fixed 03 §3.7
    code, never upstream text. The agent-API variant that omits ``body_excerpt`` and
    ``instruction`` is a later ticket.
    """

    id: PositiveId | None = None
    account_id: int | None = Field(default=None, ge=1)
    item_id: int | None = Field(default=None, ge=1)
    kind: SendKind
    origin: SendOrigin
    composed_by: ComposedBy
    instruction: str | None = None
    in_reply_to: SingleLine | None = None
    original_uid: int | None = Field(default=None, ge=1)
    original_folder: SingleLine | None = Field(default=None, max_length=MAX_FOLDER_CHARS)
    original_uidvalidity: int | None = Field(default=None, ge=1)
    to_addrs: list[PlainAddress] = Field(default_factory=list)
    cc_addrs: list[PlainAddress] = Field(default_factory=list)
    bcc_addrs: list[PlainAddress] = Field(default_factory=list)
    subject: SingleLine
    text: str | None = None
    body_excerpt: str | None = Field(default=None, max_length=MAX_EXCERPT_CHARS)
    body_chars: int = Field(ge=0)
    message_id: SingleLine
    status: SentStatus
    error: ErrorCode | None = None
    saved_to_sent: bool = False
    model_name: SingleLine | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    created_by: SingleLine | None = None
    created_at: AwareDatetime | None = None
