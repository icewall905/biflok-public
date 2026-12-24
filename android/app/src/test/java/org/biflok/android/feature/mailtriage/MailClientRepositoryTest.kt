package org.biflok.android.feature.mailtriage

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import mockwebserver3.MockResponse
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * The mail client routes of mail-client-plan/02 §2.3 (`/admin/api/mail/…`), through the same
 * MockWebServer + fixture pattern as [MailTriageRepositoryTest]. The read routes follow
 * server/biflok/mailsend/api.py (MC-12); send and sent pin the shapes 02 §2.3 writes down.
 */
class MailClientRepositoryTest {
    private lateinit var harness: MailTriageTestHarness

    @Before
    fun setUp() {
        harness = MailTriageTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    private fun bodyOf(request: mockwebserver3.RecordedRequest): JsonObject =
        BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject

    @Test
    fun mailAccountsParseFixtureAndUseTheMailRoute() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")

            val accounts = (harness.repository().mailAccounts() as Outcome.Ok).value

            assertEquals(2, accounts.size)
            val personal = accounts.first()
            assertEquals(4L, personal.id)
            assertEquals("Personal", personal.label)
            assertEquals("me@example.org", personal.address)
            assertTrue(personal.canSend)
            assertEquals("Sent", personal.sentFolder)
            val work = accounts.last()
            assertEquals(7L, work.id)
            assertFalse(work.canSend)
            assertNull(work.sentFolder)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts", request.url.encodedPath)
        }

    @Test
    fun mailFoldersParseEverySpecialValue() =
        runBlocking {
            harness.enqueueFixture("mail_folders.json")

            val folders = (harness.repository().mailFolders(accountId = 4L) as Outcome.Ok).value

            assertEquals(7, folders.size)
            assertEquals("INBOX", folders.first().name)
            assertEquals("Inbox", folders.first().display)
            assertEquals(
                listOf("inbox", "sent", "drafts", "trash", "junk", "archive"),
                folders.take(6).map { it.special },
            )
            assertEquals("Receipts", folders.last().name)
            assertNull(folders.last().special)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts/4/folders", request.url.encodedPath)
        }

    @Test
    fun mailMessagesParsePageAndSendPagingFilters() =
        runBlocking {
            harness.enqueueFixture("mail_messages_page.json")

            val page =
                (
                    harness.repository().mailMessages(
                        accountId = 4L,
                        folder = "INBOX",
                        offset = 3,
                        limit = 20,
                        query = "lunch",
                        unread = true,
                    ) as Outcome.Ok
                ).value

            assertEquals(3, page.messages.size)
            assertEquals(3, page.nextOffset)
            val first = page.messages.first()
            assertEquals(101L, first.uid)
            assertEquals("INBOX", first.folder)
            assertEquals("2026-12-19T11:57:30Z", first.date)
            assertEquals("Ada", first.fromName)
            assertEquals("ada@example.net", first.fromAddr)
            assertEquals("me@example.org", first.to)
            assertEquals("Lunch on Friday?", first.subject)
            assertTrue(first.unread)
            assertFalse(first.hasAttachments)
            assertEquals(9001L, first.triage?.itemId)
            assertEquals("important", first.triage?.decision)
            assertEquals(true, first.triage?.important)
            val second = page.messages[1]
            assertFalse(second.unread)
            assertTrue(second.hasAttachments)
            assertEquals("not_important", second.triage?.decision)
            val third = page.messages[2]
            assertNull(third.fromName)
            assertNull(third.triage)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages", request.url.encodedPath)
            assertEquals("INBOX", request.url.queryParameter("folder"))
            assertEquals("3", request.url.queryParameter("offset"))
            assertEquals("20", request.url.queryParameter("limit"))
            assertEquals("lunch", request.url.queryParameter("q"))
            assertEquals("true", request.url.queryParameter("unread"))
        }

    @Test
    fun mailMessagesDefaultsToInboxFiftyAndCapsTheLimit() =
        runBlocking {
            val repository = harness.repository()

            harness.enqueueFixture("mail_messages_page.json")
            repository.mailMessages(accountId = 4L)
            val request = harness.takeRequest()
            assertEquals("INBOX", request.url.queryParameter("folder"))
            assertEquals("0", request.url.queryParameter("offset"))
            assertEquals("50", request.url.queryParameter("limit"))
            assertNull(request.url.queryParameter("q"))
            assertNull(request.url.queryParameter("unread"))

            harness.enqueueFixture("mail_messages_page.json")
            repository.mailMessages(accountId = 4L, limit = 500)
            // The server's messages route takes limit 1…50 and answers 422 above it.
            assertEquals("50", harness.takeRequest().url.queryParameter("limit"))

            harness.enqueueFixture("mail_messages_page.json")
            repository.mailMessages(accountId = 4L, limit = 51)
            assertEquals("50", harness.takeRequest().url.queryParameter("limit"))

            harness.enqueueFixture("mail_messages_page.json")
            repository.mailMessages(accountId = 4L, limit = 0)
            assertEquals("1", harness.takeRequest().url.queryParameter("limit"))
        }

    @Test
    fun mailMessageDetailParsesTheServerShapeAndIgnoresUnknownFields() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail_server.json")

            val detail =
                (harness.repository().mailMessage(accountId = 4L, uid = 102L, folder = "INBOX") as Outcome.Ok).value

            assertEquals(102L, detail.uid)
            assertEquals("INBOX", detail.folder)
            assertEquals(7712L, detail.uidvalidity)
            assertNull(detail.messageId)
            // The server sends the Date header text as returned by mail.py, not an ISO instant.
            assertEquals("Sat, 19 Dec 2026 12:57:30 +0100", detail.date)
            // `from` is the plain address of MessageDetail.from_ (alias "from"); `to` keeps the header.
            assertEquals("ada@example.net", detail.from)
            assertNull(detail.replyTo)
            assertEquals("Me <me@example.org>", detail.to)
            assertNull(detail.cc)
            assertEquals("Long notes", detail.subject)
            assertEquals("Line one", detail.text)
            assertTrue(detail.textTruncated)
            assertFalse(detail.unread)
            val attachment = detail.attachments.single()
            assertEquals(0, attachment.index)
            assertNull(attachment.filename)
            assertEquals(0L, attachment.size)
            assertEquals("application/octet-stream", attachment.contentType)
            assertEquals(9002L, detail.triage?.itemId)
            assertEquals("unknown_decision", detail.triage?.decision)
            assertNull(detail.triage?.important)
        }

    @Test
    fun mailReadAnswersWithExtraFieldsStillParse() =
        runBlocking {
            val repository = harness.repository()

            val accounts = """[{"id": 4, "label": "P", "address": "me@example.org", "can_send": true, "sent_folder": null, "new": 1}]"""
            harness.enqueueJson(200, accounts)
            val account = (repository.mailAccounts() as Outcome.Ok).value.single()
            assertEquals(4L, account.id)
            assertTrue(account.canSend)
            assertNull(account.sentFolder)

            harness.enqueueJson(200, """[{"name": "INBOX", "display": "Inbox", "special": "inbox", "flags": []}]""")
            assertEquals("inbox", (repository.mailFolders(4L) as Outcome.Ok).value.single().special)

            harness.enqueueJson(200, """{"messages": [], "next_offset": null, "uidvalidity": 7}""")
            val page = (repository.mailMessages(4L) as Outcome.Ok).value
            assertTrue(page.messages.isEmpty())
            assertNull(page.nextOffset)

            harness.enqueueJson(200, """{"to": ["ada@example.net"], "cc": [], "subject": null, "quoted": null, "extra": true}""")
            val preview = (repository.mailReplyPreview(4L, 101L) as Outcome.Ok).value
            assertEquals(listOf("ada@example.net"), preview.to)
            assertNull(preview.subject)

            harness.enqueueJson(200, """{"signature": null, "other": "x"}""")
            assertNull((repository.mailPreferences() as Outcome.Ok).value.signature)
        }

    @Test
    fun mailMessageDetailParsesFixtureWithAttachmentsAndTriage() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail.json")

            val detail =
                (harness.repository().mailMessage(accountId = 4L, uid = 101L, folder = "INBOX") as Outcome.Ok).value

            assertEquals(101L, detail.uid)
            assertEquals("INBOX", detail.folder)
            assertEquals(7712L, detail.uidvalidity)
            assertEquals("<abc123@example.net>", detail.messageId)
            assertEquals("2026-12-19T11:57:30Z", detail.date)
            assertEquals("Ada <ada@example.net>", detail.from)
            assertEquals("ada@example.net", detail.replyTo)
            assertEquals("me@example.org", detail.to)
            assertEquals("team@example.net", detail.cc)
            assertEquals("Lunch on Friday?", detail.subject)
            assertEquals("Are you free for lunch on Friday? Ada", detail.text)
            assertFalse(detail.textTruncated)
            assertTrue(detail.unread)
            assertEquals(2, detail.attachments.size)
            val attachment = detail.attachments.first()
            assertEquals(1, attachment.index)
            assertEquals("menu.pdf", attachment.filename)
            assertEquals(48213L, attachment.size)
            assertEquals("application/pdf", attachment.contentType)
            assertEquals("photo.jpg", detail.attachments.last().filename)
            assertEquals(9001L, detail.triage?.itemId)
            assertEquals("important", detail.triage?.decision)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/101", request.url.encodedPath)
            assertEquals("INBOX", request.url.queryParameter("folder"))
        }

    @Test
    fun mailAttachmentReturnsTheBytes() =
        runBlocking {
            harness.server.enqueue(
                MockResponse
                    .Builder()
                    .code(200)
                    .addHeader("Content-Type", "application/octet-stream")
                    .addHeader("Content-Disposition", "attachment; filename=menu.pdf")
                    .body("PDF-BYTES")
                    .build(),
            )

            val bytes =
                (harness.repository().mailAttachment(accountId = 4L, uid = 101L, index = 1, folder = "INBOX") as Outcome.Ok).value

            assertEquals("PDF-BYTES", bytes.decodeToString())

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/101/attachments/1", request.url.encodedPath)
            assertEquals("INBOX", request.url.queryParameter("folder"))
        }

    @Test
    fun setMailSeenPostsFolderAndSeen() =
        runBlocking {
            harness.enqueueFixture("mail_seen.json")

            val answer =
                (harness.repository().setMailSeen(accountId = 4L, uid = 101L, folder = "INBOX", seen = true) as Outcome.Ok).value

            assertFalse(answer.unread)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/101/seen", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals(JsonPrimitive("INBOX"), body["folder"])
            assertEquals(JsonPrimitive(true), body["seen"])
        }

    @Test
    fun mailReplyPreviewParsesTheServerChosenRecipients() =
        runBlocking {
            harness.enqueueFixture("mail_reply_preview.json")

            val preview =
                (harness.repository().mailReplyPreview(accountId = 4L, uid = 101L, folder = "INBOX", all = true) as Outcome.Ok).value

            assertEquals(listOf("ada@example.net"), preview.to)
            assertEquals(listOf("team@example.net"), preview.cc)
            assertEquals("Re: Lunch on Friday?", preview.subject)
            assertTrue(preview.quoted?.contains("Are you free for lunch on Friday?") == true)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/101/reply-preview", request.url.encodedPath)
            assertEquals("INBOX", request.url.queryParameter("folder"))
            assertEquals("true", request.url.queryParameter("all"))
        }

    @Test
    fun sendMailReplySendsNoRecipientsAndParsesSentMail() =
        runBlocking {
            harness.enqueueFixture("mail_sent.json", code = 201)

            val sent =
                (
                    harness.repository().sendMail(
                        accountId = 4L,
                        request = SendMailRequest(kind = "reply", text = "Yes, Friday works for me.", folder = "INBOX", uid = 101L),
                    ) as Outcome.Ok
                ).value

            assertEquals(501L, sent.id)
            assertEquals(4L, sent.accountId)
            assertEquals(9001L, sent.itemId)
            assertEquals("reply", sent.kind)
            assertEquals("android", sent.origin)
            assertEquals("person", sent.composedBy)
            assertEquals("<abc123@example.net>", sent.inReplyTo)
            assertEquals(listOf("ada@example.net"), sent.toAddrs)
            assertEquals("Re: Lunch on Friday?", sent.subject)
            assertEquals("Yes, Friday works for me. See you at noon.", sent.text)
            assertEquals("Yes, Friday works for me. See you at noon.", sent.bodyExcerpt)
            assertEquals(42, sent.bodyChars)
            assertEquals("<reply-501@example.org>", sent.messageId)
            assertEquals("sent", sent.status)
            assertNull(sent.error)
            assertTrue(sent.savedToSent)
            assertEquals("ice", sent.createdBy)
            assertEquals("2026-12-19T12:30:00Z", sent.createdAt)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/mail/accounts/4/send", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals(JsonPrimitive("reply"), body["kind"])
            assertEquals(JsonPrimitive("Yes, Friday works for me."), body["text"])
            assertEquals(JsonPrimitive("INBOX"), body["folder"])
            assertEquals(JsonPrimitive(101), body["uid"])
            // D4: a reply carries no recipients — the server chooses them (03 §3.2).
            assertFalse(body.containsKey("to"))
            assertFalse(body.containsKey("cc"))
            assertFalse(body.containsKey("bcc"))
            assertFalse(body.containsKey("subject"))
        }

    @Test
    fun sendMailReplyAllSendsNoRecipientsOnTheWire() =
        runBlocking {
            harness.enqueueFixture("mail_sent.json", code = 201)

            harness.repository().sendMail(
                accountId = 4L,
                request = SendMailRequest(kind = "reply_all", text = "Count me in.", folder = "INBOX", uid = 101L),
            )

            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/send", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals(JsonPrimitive("reply_all"), body["kind"])
            // D4: reply_all recipients are the server's (03 §3.2); none go on the wire.
            assertFalse(body.containsKey("to"))
            assertFalse(body.containsKey("cc"))
            assertFalse(body.containsKey("bcc"))
            assertEquals(setOf("kind", "text", "folder", "uid"), body.keys)
        }

    @Test
    fun askPostmasterAnswerCarriesTheSentText() =
        runBlocking {
            harness.enqueueFixture("mail_sent_postmaster.json", code = 201)

            val sent =
                (
                    harness.repository().askPostmaster(
                        accountId = 4L,
                        uid = 101L,
                        request = AskPostmasterRequest(folder = "INBOX", instruction = "tell her Friday works"),
                    ) as Outcome.Ok
                ).value

            assertEquals("postmaster", sent.composedBy)
            assertEquals("Hi Ada,\n\nFriday works for me. See you at noon.\n\nIce", sent.text)
            assertEquals(listOf("team@example.net"), sent.ccAddrs)
            assertFalse(sent.savedToSent)
        }

    @Test
    fun sendErrorsNamingAFixedCodeCarryItsMessage() =
        runBlocking {
            val repository = harness.repository()
            val request = SendMailRequest(kind = "new", text = "Hi", to = listOf("ada@example.net"), subject = "Hi")

            harness.enqueueJson(409, "{\"detail\": {\"code\": \"rate_limited\", \"message\": \"x\"}}")
            val conflict = (repository.sendMail(accountId = 4L, request = request) as Outcome.Err).error
            assertTrue(conflict is ApiError.Conflict)
            assertEquals("You have sent a lot of mail in a short time. Try again later.", (conflict as ApiError.Conflict).message)

            harness.enqueueJson(503, "{\"detail\": \"send_disabled\"}")
            assertEquals(
                Outcome.Err(ApiError.Server("Sending mail is switched off on this server.")),
                repository.sendMail(accountId = 4L, request = request),
            )

            harness.enqueueJson(422, "{\"detail\": {\"error\": \"no_reply_address\"}}")
            assertEquals(
                Outcome.Err(ApiError.Validation("This mail has no address to reply to.")),
                repository.mailReplyPreview(accountId = 4L, uid = 101L),
            )
        }

    @Test
    fun replyPreviewErrorsUseTheServerShapes() =
        runBlocking {
            val repository = harness.repository()

            harness.enqueueJson(422, """{"detail": {"code": "no_reply_address", "message": "This mail has no address to reply to."}}""")
            val refused = (repository.mailReplyPreview(accountId = 4L, uid = 101L) as Outcome.Err).error
            assertTrue(refused.isNoReplyAddress())

            harness.enqueueJson(404, """{"detail": {"code": "original_gone", "message": "That mail is no longer in the mailbox."}}""")
            assertEquals(Outcome.Err(ApiError.NotFound), repository.mailReplyPreview(accountId = 4L, uid = 101L))

            harness.enqueueJson(404, """{"detail": "Mail account not found"}""")
            val account = (repository.mailReplyPreview(accountId = 9L, uid = 101L) as Outcome.Err).error
            assertEquals(ApiError.Server("That mail account is not available."), account)
            assertEquals("That mail account is not available.", mailSendErrorText(account, aboutAMessage = true))
            assertFalse(account.isNoReplyAddress())
        }

    @Test
    fun sendMailForwardSendsTheTypedRecipients() =
        runBlocking {
            harness.enqueueFixture("mail_sent.json", code = 201)

            harness.repository().sendMail(
                accountId = 4L,
                request =
                    SendMailRequest(
                        kind = "forward",
                        text = "See below.",
                        folder = "INBOX",
                        uid = 101L,
                        to = listOf("hugo@example.net"),
                        cc = listOf("team@example.net"),
                        bcc = listOf("archive@example.org"),
                        subject = "Fwd: Lunch on Friday?",
                    ),
            )

            val body = bodyOf(harness.takeRequest())
            assertEquals(JsonPrimitive("forward"), body["kind"])
            assertEquals(JsonPrimitive("hugo@example.net"), body["to"]?.jsonArray?.single())
            assertEquals(JsonPrimitive("team@example.net"), body["cc"]?.jsonArray?.single())
            assertEquals(JsonPrimitive("archive@example.org"), body["bcc"]?.jsonArray?.single())
            assertEquals(JsonPrimitive("Fwd: Lunch on Friday?"), body["subject"])
        }

    @Test
    fun askPostmasterPostsTheInstructionAndParsesSentMail() =
        runBlocking {
            harness.enqueueFixture("mail_sent.json", code = 201)

            val sent =
                (
                    harness.repository().askPostmaster(
                        accountId = 4L,
                        uid = 101L,
                        request = AskPostmasterRequest(folder = "INBOX", instruction = "tell him I got it", replyAll = true),
                    ) as Outcome.Ok
                ).value

            assertEquals(501L, sent.id)
            assertEquals("sent", sent.status)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/101/ask-postmaster", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals(JsonPrimitive("INBOX"), body["folder"])
            assertEquals(JsonPrimitive("tell him I got it"), body["instruction"])
            assertEquals(JsonPrimitive(true), body["reply_all"])
        }

    @Test
    fun sentMailParsesTheListAndSendsKeysetParams() =
        runBlocking {
            harness.enqueueFixture("mail_sent_list.json")

            val sent = (harness.repository().sentMail(limit = 2, beforeId = 500L) as Outcome.Ok).value

            assertEquals(3, sent.size)
            val first = sent.first()
            assertEquals(501L, first.id)
            assertEquals("reply", first.kind)
            assertEquals("android", first.origin)
            assertEquals("person", first.composedBy)
            assertEquals("sent", first.status)
            assertTrue(first.savedToSent)
            assertNull(first.error)
            val failed = sent[1]
            assertEquals("new", failed.kind)
            assertEquals("console", failed.origin)
            assertEquals("failed", failed.status)
            assertEquals("smtp_refused_recipient", failed.error)
            assertFalse(failed.savedToSent)
            assertEquals(listOf("hugo@example.net"), failed.toAddrs)
            assertEquals(listOf("team@example.net"), failed.ccAddrs)
            val postmaster = sent[2]
            assertEquals("postmaster", postmaster.composedBy)
            assertEquals("matrix", postmaster.origin)
            assertEquals("tell him I got it", postmaster.instruction)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/sent", request.url.encodedPath)
            assertEquals("2", request.url.queryParameter("limit"))
            assertEquals("500", request.url.queryParameter("before_id"))
        }

    @Test
    fun preferencesGetAndPutRoundTripTheSignature() =
        runBlocking {
            val repository = harness.repository()

            harness.enqueueFixture("mail_preferences.json")
            val preferences = (repository.mailPreferences() as Outcome.Ok).value
            assertEquals("Kind regards,\nIce", preferences.signature)
            val get = harness.takeRequest()
            assertEquals("GET", get.method)
            assertEquals("/admin/api/mail/preferences", get.url.encodedPath)

            harness.enqueueFixture("mail_preferences.json")
            val saved = (repository.updateMailPreferences("Kind regards,\nIce") as Outcome.Ok).value
            assertEquals("Kind regards,\nIce", saved.signature)
            val put = harness.takeRequest()
            assertEquals("PUT", put.method)
            assertEquals("/admin/api/mail/preferences", put.url.encodedPath)
            assertEquals(JsonPrimitive("Kind regards,\nIce"), bodyOf(put)["signature"])
        }

    @Test
    fun cachedMailMessagesUseTheCachedRouteAndSendSearchFilters() =
        runBlocking {
            harness.enqueueFixture("mail_messages_page.json")

            val page =
                (
                    harness.repository().mailCachedMessages(
                        accountId = 4L,
                        folder = "Archive",
                        offset = 3,
                        limit = 20,
                        query = "lunch",
                        unread = true,
                    ) as Outcome.Ok
                ).value

            assertEquals(3, page.messages.size)
            assertEquals(3, page.nextOffset)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/cached", request.url.encodedPath)
            assertEquals("Archive", request.url.queryParameter("folder"))
            assertEquals("3", request.url.queryParameter("offset"))
            assertEquals("20", request.url.queryParameter("limit"))
            assertEquals("lunch", request.url.queryParameter("q"))
            assertEquals("true", request.url.queryParameter("unread"))
        }

    @Test
    fun cachedMailMessagesDefaultAndCapTheLimit() =
        runBlocking {
            val repository = harness.repository()

            harness.enqueueFixture("mail_messages_page.json")
            repository.mailCachedMessages(accountId = 4L, query = "ada")
            val request = harness.takeRequest()
            assertEquals("INBOX", request.url.queryParameter("folder"))
            assertEquals("0", request.url.queryParameter("offset"))
            assertEquals("50", request.url.queryParameter("limit"))
            assertEquals("ada", request.url.queryParameter("q"))
            assertNull(request.url.queryParameter("unread"))

            harness.enqueueFixture("mail_messages_page.json")
            repository.mailCachedMessages(accountId = 4L, limit = 500, query = "ada")
            assertEquals("50", harness.takeRequest().url.queryParameter("limit"))

            harness.enqueueFixture("mail_messages_page.json")
            repository.mailCachedMessages(accountId = 4L, limit = 0, query = "ada")
            assertEquals("1", harness.takeRequest().url.queryParameter("limit"))
        }

    @Test
    fun cachedMailSearchSurfacesTheServerValidationText() =
        runBlocking {
            harness.enqueueJson(422, """{"detail": "Search text must be ASCII"}""")

            val outcome = harness.repository().mailCachedMessages(accountId = 4L, query = "héllo")

            assertEquals(Outcome.Err(ApiError.Validation("Search text must be ASCII")), outcome)
            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/cached", request.url.encodedPath)
            assertEquals("héllo", request.url.queryParameter("q"))
        }

    @Test
    fun mailCacheGetAndPutRoundTripTheMonthsChoice() =
        runBlocking {
            val repository = harness.repository()

            harness.enqueueJson(200, """{"months": 6}""")
            val loaded = (repository.mailCache() as Outcome.Ok).value
            assertEquals(6, loaded.months)
            val get = harness.takeRequest()
            assertEquals("GET", get.method)
            assertEquals("/admin/api/mail/cache", get.url.encodedPath)

            harness.enqueueJson(200, """{"months": 24}""")
            val saved = (repository.updateMailCache(24) as Outcome.Ok).value
            assertEquals(24, saved.months)
            val put = harness.takeRequest()
            assertEquals("PUT", put.method)
            assertEquals("/admin/api/mail/cache", put.url.encodedPath)
            assertEquals(JsonPrimitive(24), bodyOf(put)["months"])
        }

    @Test
    fun mailCachePutRejectsAnInvalidChoiceWithTheServerText() =
        runBlocking {
            harness.enqueueJson(422, """{"detail": "Input should be 3, 6, 12 or 24"}""")

            val outcome = harness.repository().updateMailCache(5)

            assertEquals(Outcome.Err(ApiError.Validation("Input should be 3, 6, 12 or 24")), outcome)
            val put = harness.takeRequest()
            assertEquals("PUT", put.method)
            assertEquals("/admin/api/mail/cache", put.url.encodedPath)
            assertEquals(JsonPrimitive(5), bodyOf(put)["months"])
        }

    @Test
    fun mailRoutesMapHttpErrors() =
        runBlocking {
            val repository = harness.repository()

            harness.enqueueJson(
                404,
                """{"detail": {"code": "original_gone", "message": "That mail is no longer in the mailbox."}}""",
            )
            assertEquals(Outcome.Err(ApiError.NotFound), repository.mailMessage(accountId = 4L, uid = 999L))
            assertEquals("/admin/api/mail/accounts/4/messages/999", harness.takeRequest().url.encodedPath)

            harness.enqueueFixture("error_409.json", code = 409)
            val conflict =
                repository.sendMail(
                    accountId = 4L,
                    request = SendMailRequest(kind = "new", text = "Hi", to = listOf("ada@example.net"), subject = "Hi"),
                ) as Outcome.Err
            assertTrue(conflict.error is ApiError.Conflict)

            harness.enqueueFixture("error_422.json", code = 422)
            assertEquals(
                Outcome.Err(ApiError.Validation("String should have at least 1 character")),
                repository.sendMail(accountId = 4L, request = SendMailRequest(kind = "reply", text = "")),
            )

            harness.enqueueJson(503, "{\"detail\": \"Sending mail is switched off on this server.\"}")
            assertEquals(
                Outcome.Err(ApiError.Server("Sending mail is switched off on this server.")),
                repository.sendMail(
                    accountId = 4L,
                    request = SendMailRequest(kind = "new", text = "Hi", to = listOf("ada@example.net"), subject = "Hi"),
                ),
            )

            harness.enqueueFixture("error_401.json", code = 401)
            assertEquals(Outcome.Err(ApiError.Unauthorized), repository.mailAccounts())
        }
}
