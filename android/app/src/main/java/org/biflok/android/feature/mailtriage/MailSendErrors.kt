package org.biflok.android.feature.mailtriage

import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError

/**
 * The messages people are shown when sending fails (mail-client-plan/03 §3.7), by the fixed
 * error code the server answers with. The server never passes upstream text through (03 §3.7);
 * these strings are Biflok's own and match `server/biflok/mailsend/models.py` ERROR_MESSAGES.
 */
object MailSendErrors {
    const val ORIGINAL_GONE = "original_gone"
    const val NO_REPLY_ADDRESS = "no_reply_address"
    const val CONFIRM_PERMANENT = "confirm_permanent"

    /**
     * The mail-account 404, which names no fixed code: `{"detail": "Mail account not found"}`
     * (`server/biflok/mailsend/api.py` ACCOUNT_NOT_FOUND, D9 — the account is not the caller's
     * own, unknown or disabled). A 404 with no body reads the same in [apiErrorFor].
     */
    const val ACCOUNT_NOT_FOUND = "mail_account_not_found"

    val MESSAGES: Map<String, String> =
        mapOf(
            "send_disabled" to "Sending mail is switched off on this server.",
            "smtp_not_configured" to "This account has no outgoing mail server. Add it under Settings → Accounts.",
            "rate_limited" to "You have sent a lot of mail in a short time. Try again later.",
            NO_REPLY_ADDRESS to "This mail has no address to reply to.",
            "compose_failed" to "Postmaster could not write a reply. Try again or write it yourself.",
            "no_folder" to "This mailbox has no such folder.",
            "same_folder" to "The message is already in that folder.",
            CONFIRM_PERMANENT to "This deletes the message for good.",
            "smtp_auth_failed" to "The mail server refused the login.",
            "smtp_refused_recipient" to "The mail server refused one of the addresses.",
            "smtp_unreachable" to "The mail server could not send this message.",
            "smtp_timeout" to "The mail server could not send this message.",
            "smtp_tls_failed" to "The mail server could not send this message.",
            "smtp_rejected" to "The mail server could not send this message.",
            ORIGINAL_GONE to "That mail is no longer in the mailbox.",
            // Server text, not a fixed code: a plain 404 is about the account, a neutral text.
            ACCOUNT_NOT_FOUND to "That mail account is not available.",
        )

    /** The 03 §3.7 message for [code], or null when [code] is not one of the fixed codes. */
    fun messageFor(code: String?): String? = code?.let { MESSAGES[it] }

    /**
     * The fixed error code in an error answer's body. The server answers
     * `{"detail": {"code": "<code>", "message": …}}` (server/biflok/mailsend/api.py);
     * `{"detail": "<code>"}` and `{"detail": {"error": "<code>", …}}` are read too, and the
     * server's `{"detail": "Mail account not found"}` reads as [ACCOUNT_NOT_FOUND]. Anything
     * else is no code.
     */
    fun codeIn(body: String?): String? {
        if (body.isNullOrBlank()) return null
        val root = runCatching { BiflokJson.parseToJsonElement(body) }.getOrNull() as? JsonObject ?: return null
        return codeIn(root["detail"])?.takeIf { it in MESSAGES }
    }

    private fun codeIn(detail: JsonElement?): String? =
        when (detail) {
            is JsonPrimitive ->
                detail.takeIf { it.isString }?.content?.let {
                    when (it.trim()) {
                        "Mail account not found" -> ACCOUNT_NOT_FOUND
                        else -> it
                    }
                }
            is JsonObject ->
                (detail["code"] as? JsonPrimitive)?.takeIf { it.isString }?.content
                    ?: (detail["error"] as? JsonPrimitive)?.takeIf { it.isString }?.content
            else -> null
        }

    /**
     * [ApiError.fromHttp] for the send routes, with the message replaced by the 03 §3.7 text
     * when the body names a fixed code. The error's kind (conflict, validation, server) is kept.
     * A 404 keeps [ApiError.NotFound] only for `original_gone`; a 404 naming no code is about
     * the account ([ACCOUNT_NOT_FOUND]), so it becomes [ApiError.Server] with that text
     * (ApiError has no not-found kind that carries a message; the mail screens show the text).
     */
    fun apiErrorFor(
        status: Int,
        body: String?,
    ): ApiError {
        val code = codeIn(body) ?: if (status == 404) ACCOUNT_NOT_FOUND else null
        val base = ApiError.fromHttp(status, body)
        val message = messageFor(code) ?: return base
        if (base is ApiError.NotFound) {
            // Only `original_gone` stays a bare NotFound; an account 404 carries a neutral text.
            return if (code == ACCOUNT_NOT_FOUND) ApiError.Server(message) else base
        }
        return when (base) {
            is ApiError.Conflict -> base.copy(message = message)
            is ApiError.Validation -> base.copy(message = message)
            is ApiError.Server -> base.copy(message = message)
            is ApiError.Forbidden -> base.copy(message = message)
            else -> base
        }
    }
}

/** A delete that can only be permanent was asked without `permanent` (409 `confirm_permanent`). */
fun ApiError.needsPermanentDelete(): Boolean =
    this is ApiError.Conflict && message == MailSendErrors.MESSAGES.getValue(MailSendErrors.CONFIRM_PERMANENT)

/** The reply preview was refused because the original has no address to reply to (422 `no_reply_address`). */
fun ApiError.isNoReplyAddress(): Boolean =
    this is ApiError.Validation && message == MailSendErrors.MESSAGES.getValue(MailSendErrors.NO_REPLY_ADDRESS)

/**
 * What the compose, Ask Postmaster and Sent screens show for a failed call. A 404 on a call
 * about one message means the mail left the mailbox (03 §3.7 `original_gone`; [MailSendErrors.apiErrorFor]
 * keeps NotFound only for that code, and an account-level 404 arrives as [MailSendErrors.ACCOUNT_NOT_FOUND]);
 * everything else shows the error's message, which [MailSendErrors.apiErrorFor] already set to the
 * 03 §3.7 text when the server named a code.
 */
fun mailSendErrorText(
    error: ApiError,
    aboutAMessage: Boolean,
): String =
    when {
        error is ApiError.NotFound && aboutAMessage -> MailSendErrors.MESSAGES.getValue(MailSendErrors.ORIGINAL_GONE)
        else -> mailTriageErrorText(error)
    }

/** The 03 §3.7 message for a [SentMailDto] that came back failed or refused; null when it was sent. */
fun sentMailFailureText(sent: SentMailDto): String? =
    when {
        sent.status == "sent" -> null
        else -> MailSendErrors.messageFor(sent.error) ?: "The mail server could not send this message."
    }
