package org.biflok.android.feature.mailtriage

import org.biflok.android.core.net.ApiError
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The 03 §3.7 messages by code (MC-23) and the error bodies they are read from. */
class MailSendErrorsTest {
    @Test
    fun everyCodeOf03Section37HasItsMessage() {
        // The 12 fixed 03 §3.7 codes, the three move/delete codes, and the account 404 (plain text).
        assertEquals(16, MailSendErrors.MESSAGES.size)
        assertEquals("This deletes the message for good.", MailSendErrors.messageFor("confirm_permanent"))
        assertEquals("Sending mail is switched off on this server.", MailSendErrors.messageFor("send_disabled"))
        assertEquals("The mail server refused one of the addresses.", MailSendErrors.messageFor("smtp_refused_recipient"))
        listOf("smtp_unreachable", "smtp_timeout", "smtp_tls_failed", "smtp_rejected").forEach {
            assertEquals("The mail server could not send this message.", MailSendErrors.messageFor(it))
        }
        assertEquals("That mail is no longer in the mailbox.", MailSendErrors.messageFor("original_gone"))
        assertNull(MailSendErrors.messageFor("something_else"))
        assertNull(MailSendErrors.messageFor(null))
    }

    @Test
    fun codesAreReadFromEachProvisionalBodyShape() {
        assertEquals("rate_limited", MailSendErrors.codeIn("""{"detail": "rate_limited"}"""))
        assertEquals("smtp_timeout", MailSendErrors.codeIn("""{"detail": {"code": "smtp_timeout"}}"""))
        assertEquals("compose_failed", MailSendErrors.codeIn("""{"detail": {"error": "compose_failed", "message": "m"}}"""))
        // Free text, unknown codes and junk are no code: the server's own message stays.
        assertNull(MailSendErrors.codeIn("""{"detail": "Sending mail is switched off on this server."}"""))
        assertNull(MailSendErrors.codeIn("""{"detail": {"code": "made_up"}}"""))
        assertNull(MailSendErrors.codeIn("""{"detail": [{"msg": "bad"}]}"""))
        assertNull(MailSendErrors.codeIn("not json"))
        assertNull(MailSendErrors.codeIn(null))
    }

    @Test
    fun apiErrorKeepsItsKindAndTakesTheFixedMessage() {
        assertEquals(
            ApiError.Server("The mail server refused the login."),
            MailSendErrors.apiErrorFor(502, """{"detail": {"code": "smtp_auth_failed", "message": "535 5.7.8 upstream text"}}"""),
        )
        assertEquals(ApiError.Unauthorized, MailSendErrors.apiErrorFor(401, """{"detail": "send_disabled"}"""))
        assertEquals(ApiError.Validation("bad"), MailSendErrors.apiErrorFor(422, """{"detail": [{"msg": "bad"}]}"""))
    }

    @Test
    fun failedOrRefusedRowsShowTheirCodesMessage() {
        assertNull(sentMailFailureText(SentMailDto(status = "sent")))
        assertEquals(
            "This mail has no address to reply to.",
            sentMailFailureText(SentMailDto(status = "refused", error = "no_reply_address")),
        )
        assertEquals("The mail server could not send this message.", sentMailFailureText(SentMailDto(status = "failed")))
    }

    @Test
    fun addressListsSplitOnCommasAndRefuseNonPlainAddresses() {
        val parsed = parseAddressList(" ada@example.net, , Ada@Example.net;hugo@example.net\nAda <x@y.z>, not an address ")
        assertEquals(listOf("ada@example.net", "hugo@example.net"), parsed.addresses)
        assertEquals(listOf("Ada <x@y.z>", "not an address"), parsed.invalid)
        assertEquals(ParsedAddresses(emptyList(), emptyList()), parseAddressList("   "))
    }

    @Test
    fun aCodedNotFoundIsOriginalGoneAndAPlainOneIsTheAccount() {
        // server/biflok/mailsend/api.py ACCOUNT_NOT_FOUND, the server's own text with no code.
        assertEquals(
            MailSendErrors.ACCOUNT_NOT_FOUND,
            MailSendErrors.codeIn("""{"detail": "Mail account not found"}"""),
        )
        val gone = """{"detail": {"code": "original_gone", "message": "That mail is no longer in the mailbox."}}"""
        assertEquals(ApiError.NotFound, MailSendErrors.apiErrorFor(404, gone))
        val account = MailSendErrors.apiErrorFor(404, """{"detail": "Mail account not found"}""")
        assertEquals(ApiError.Server("That mail account is not available."), account)
        assertEquals("That mail account is not available.", mailSendErrorText(account, aboutAMessage = true))
        // A 404 with no body at all is the account too, never a message that left the mailbox.
        assertEquals(ApiError.Server("That mail account is not available."), MailSendErrors.apiErrorFor(404, null))
    }

    @Test
    fun noReplyAddressIsReadFromTheCoded422() {
        val body = """{"detail": {"code": "no_reply_address", "message": "This mail has no address to reply to."}}"""
        assertTrue(MailSendErrors.apiErrorFor(422, body).isNoReplyAddress())
        assertFalse(MailSendErrors.apiErrorFor(422, """{"detail": [{"msg": "bad"}]}""").isNoReplyAddress())
        assertFalse(ApiError.NotFound.isNoReplyAddress())
    }

    @Test
    fun aNotFoundAboutAMessageIsOriginalGone() {
        assertEquals("That mail is no longer in the mailbox.", mailSendErrorText(ApiError.NotFound, aboutAMessage = true))
        assertEquals("Not found.", mailSendErrorText(ApiError.NotFound, aboutAMessage = false))
    }
}
