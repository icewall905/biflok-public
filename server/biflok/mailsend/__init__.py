"""Mail sending and the mail client: models, constants and later the pipeline.

The package holds the shapes of ``mail-client-plan/02-data-and-api.md`` §2.3 and the error
codes of ``03-sending-and-safety.md`` §3.7; the SMTP sender, composer, store and service
of later tickets live beside them. This module re-exports the shapes in :mod:`models` so
callers import from ``biflok.mailsend`` and do not depend on file layout.
"""

from .models import (
    ERROR_MESSAGES,
    MAX_ADDRESSES,
    MAX_EXCERPT_CHARS,
    MAX_INSTRUCTION_CHARS,
    MAX_SIGNATURE_CHARS,
    MAX_SUBJECT_CHARS,
    MAX_TEXT_CHARS,
    AskPostmasterRequest,
    AttachmentEntry,
    ComposedBy,
    ErrorCode,
    FolderEntry,
    FolderSpecial,
    MailAccountSummary,
    MailPreferences,
    MessageDetail,
    MessageSummary,
    MessageTriage,
    ReplyPreview,
    SendKind,
    SendOrigin,
    SendRequest,
    SentMail,
    SentStatus,
)

__all__ = [
    "ERROR_MESSAGES",
    "MAX_ADDRESSES",
    "MAX_EXCERPT_CHARS",
    "MAX_INSTRUCTION_CHARS",
    "MAX_SIGNATURE_CHARS",
    "MAX_SUBJECT_CHARS",
    "MAX_TEXT_CHARS",
    "AskPostmasterRequest",
    "AttachmentEntry",
    "ComposedBy",
    "ErrorCode",
    "FolderEntry",
    "FolderSpecial",
    "MailAccountSummary",
    "MailPreferences",
    "MessageDetail",
    "MessageSummary",
    "MessageTriage",
    "ReplyPreview",
    "SendKind",
    "SendOrigin",
    "SendRequest",
    "SentMail",
    "SentStatus",
]
