package org.biflok.android.feature.mailtriage

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.RecordedRequest
import org.biflok.android.core.json.BiflokJson
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import java.util.Collections
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

private fun awaitUntil(
    timeoutMillis: Long = 5_000,
    condition: () -> Boolean,
) {
    val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMillis)
    while (!condition()) {
        check(System.nanoTime() < deadline) { "condition not met within $timeoutMillis ms" }
        Thread.sleep(10)
    }
}

/**
 * The compose, Ask Postmaster and Sent view models (MC-23) against MockWebServer. The server
 * answers by path, because a reply form loads the reply preview and the signature at once.
 */
class MailComposeViewModelTest {
    private lateinit var harness: MailTriageTestHarness

    /** Every request the server saw, in order, with its body read once. */
    private val seen: MutableList<Pair<RecordedRequest, String>> = Collections.synchronizedList(mutableListOf())

    /** GET answers by path (without query) → (status, body); every POST gets [post]. */
    private val gets = ConcurrentHashMap<String, Pair<Int, String>>()

    @Volatile
    private var post: Pair<Int, String> = 201 to mailTriageFixture("mail_sent.json")

    @get:Rule
    val dispatcherRule = MailTriageMainDispatcherRule()

    @Before
    fun setUp() {
        harness = MailTriageTestHarness()
        gets["/admin/api/mail/preferences"] = 200 to mailTriageFixture("mail_preferences.json")
        gets["/admin/api/mail/accounts/4/messages/101/reply-preview"] = 200 to mailTriageFixture("mail_reply_preview.json")
        harness.server.dispatcher =
            object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    seen += request to (request.body?.utf8() ?: "")
                    val (code, body) =
                        if (request.method == "GET") {
                            gets[request.url.encodedPath] ?: (404 to "{\"detail\":\"Not found\"}")
                        } else {
                            post
                        }
                    return MockResponse
                        .Builder()
                        .code(code)
                        .addHeader("Content-Type", "application/json")
                        .body(body)
                        .build()
                }
            }
    }

    @After
    fun tearDown() {
        harness.close()
    }

    private fun posts(): List<Pair<RecordedRequest, String>> = synchronized(seen) { seen.filter { it.first.method != "GET" } }

    private fun bodyOf(raw: String): JsonObject = BiflokJson.parseToJsonElement(raw).jsonObject

    private fun compose(
        kind: MailComposeKind,
        uid: Long? = 101L,
        folder: String? = "INBOX",
    ): MailComposeViewModel {
        val vm = MailComposeViewModel(harness.repository(), accountId = 4L, kind = kind, uid = uid, folder = folder)
        awaitUntil { !vm.uiState.value.loadingPreview }
        // The signature arrives on its own; wait until both GETs were answered.
        awaitUntil { seen.size >= if (kind.isReply) 2 else 1 }
        awaitUntil {
            vm.uiState.value.text
                .isNotEmpty()
        }
        return vm
    }

    private fun MailComposeViewModel.awaitSendDone() =
        awaitUntil {
            val state = uiState.value
            !state.sending && (state.sent != null || state.error != null)
        }

    @Test
    fun replyShowsTheServerRecipientsAndNothingIsSentWithoutSend() {
        val vm = compose(MailComposeKind.Reply)

        val state = vm.uiState.value
        assertEquals(listOf("ada@example.net"), state.replyTo)
        // A plain reply never shows the preview's Cc.
        assertEquals(emptyList<String>(), state.replyCc)
        assertEquals("Re: Lunch on Friday?", state.subject)
        assertTrue(checkNotNull(state.quoted).contains("Are you free for lunch"))
        // The signature prefills the text (04 §4.3).
        assertEquals("\n\nKind regards,\nIce", state.text)
        val preview =
            seen
                .first {
                    it.first.url.encodedPath
                        .endsWith("reply-preview")
                }.first
        assertEquals("false", preview.url.queryParameter("all"))
        assertEquals("INBOX", preview.url.queryParameter("folder"))

        // Loading the form only GETs: nothing goes out until Send is tapped.
        Thread.sleep(200)
        assertTrue(posts().isEmpty())
    }

    @Test
    fun replySendsNoRecipientsOnTheWire() {
        val vm = compose(MailComposeKind.Reply)
        vm.setText("Yes, Friday works.")
        vm.send()
        vm.awaitSendDone()

        val (request, raw) = posts().single()
        assertEquals("/admin/api/mail/accounts/4/send", request.url.encodedPath)
        val body = bodyOf(raw)
        assertEquals(JsonPrimitive("reply"), body["kind"])
        assertEquals(JsonPrimitive(101), body["uid"])
        assertEquals(JsonPrimitive("INBOX"), body["folder"])
        assertEquals(JsonPrimitive("Re: Lunch on Friday?"), body["subject"])
        assertFalse(body.containsKey("to"))
        assertFalse(body.containsKey("cc"))
        assertFalse(body.containsKey("bcc"))
        assertNotNull(vm.uiState.value.sent)
    }

    @Test
    fun replyAllAsksForAllRecipientsAndSendsNoToCcBccOnTheWire() {
        val vm = compose(MailComposeKind.ReplyAll)
        val preview =
            seen
                .first {
                    it.first.url.encodedPath
                        .endsWith("reply-preview")
                }.first
        assertEquals("true", preview.url.queryParameter("all"))
        assertEquals(listOf("team@example.net"), vm.uiState.value.replyCc)

        // Even with text typed into the (hidden) recipient state, a reply_all sends none (D4).
        vm.setTo("mallory@example.com")
        vm.setCc("eve@example.com")
        vm.setBcc("spy@example.com")
        vm.setText("Count me in.")
        vm.send()
        vm.awaitSendDone()

        val body = bodyOf(posts().single().second)
        assertEquals(JsonPrimitive("reply_all"), body["kind"])
        assertFalse(body.containsKey("to"))
        assertFalse(body.containsKey("cc"))
        assertFalse(body.containsKey("bcc"))
        assertFalse(posts().single().second.contains("example.com"))
    }

    @Test
    fun forwardSendsTheTypedRecipients() {
        val vm = compose(MailComposeKind.Forward)
        vm.setTo("hugo@example.net, ada@example.net")
        vm.setBcc("archive@example.org")
        vm.send()
        vm.awaitSendDone()

        val body = bodyOf(posts().single().second)
        assertEquals(JsonPrimitive("forward"), body["kind"])
        assertEquals(listOf("hugo@example.net", "ada@example.net"), body["to"]?.jsonArray?.map { (it as JsonPrimitive).content })
        assertFalse(body.containsKey("cc"))
        assertEquals(JsonPrimitive("archive@example.org"), body["bcc"]?.jsonArray?.single())
        assertEquals(JsonPrimitive(101), body["uid"])
        // An empty subject lets the server write "Fwd: …" (03 §3.2).
        assertFalse(body.containsKey("subject"))
        // No reply preview for a forward.
        assertTrue(
            seen.none {
                it.first.url.encodedPath
                    .endsWith("reply-preview")
            },
        )
    }

    @Test
    fun newMailIsCheckedBeforeAnythingIsSent() {
        val vm = compose(MailComposeKind.New, uid = null, folder = null)

        vm.setText("Hello")
        vm.send()
        assertEquals("Add at least one address under To.", vm.uiState.value.error)

        vm.setTo("Ada <ada@example.net>")
        vm.send()
        assertEquals("Not a plain address: Ada <ada@example.net>", vm.uiState.value.error)

        vm.setTo("ada@example.net")
        vm.send()
        assertEquals("Add a subject.", vm.uiState.value.error)

        vm.setTo((1..21).joinToString(",") { "p$it@example.net" })
        vm.setSubject("Hi")
        vm.send()
        assertEquals("At most 20 addresses in To, Cc and Bcc together.", vm.uiState.value.error)
        Thread.sleep(100)
        assertTrue(posts().isEmpty())

        vm.setTo("ada@example.net")
        vm.send()
        vm.awaitSendDone()
        val body = bodyOf(posts().single().second)
        assertEquals(JsonPrimitive("new"), body["kind"])
        assertEquals(JsonPrimitive("Hi"), body["subject"])
        assertFalse(body.containsKey("uid"))
        assertFalse(body.containsKey("folder"))
    }

    @Test
    fun sendErrorsShowTheFixedMessagesByCode() {
        val vm = compose(MailComposeKind.Reply)
        vm.setText("Yes.")

        post = 503 to """{"detail": {"code": "smtp_not_configured"}}"""
        vm.send()
        vm.awaitSendDone()
        assertEquals("This account has no outgoing mail server. Add it under Settings → Accounts.", vm.uiState.value.error)
        assertNull(vm.uiState.value.sent)

        post = 409 to """{"detail": "rate_limited"}"""
        vm.send()
        vm.awaitSendDone()
        assertEquals("You have sent a lot of mail in a short time. Try again later.", vm.uiState.value.error)

        post = 404 to """{"detail": {"code": "original_gone", "message": "That mail is no longer in the mailbox."}}"""
        vm.send()
        vm.awaitSendDone()
        assertEquals("That mail is no longer in the mailbox.", vm.uiState.value.error)

        // A plain-string 404 is about the account (D9), not the original.
        post = 404 to """{"detail": "Mail account not found"}"""
        vm.send()
        vm.awaitSendDone()
        assertEquals("That mail account is not available.", vm.uiState.value.error)

        // A 201 that records a failed send shows its code's message, not "sent".
        val failed =
            mailTriageFixture("mail_sent.json")
                .replace("\"status\": \"sent\"", "\"status\": \"failed\"")
                .replace("\"error\": null", "\"error\": \"smtp_auth_failed\"")
        post = 201 to failed
        vm.send()
        vm.awaitSendDone()
        assertEquals("The mail server refused the login.", vm.uiState.value.error)
        assertNull(vm.uiState.value.sent)
    }

    @Test
    fun aReplyPreviewWithoutAddressCannotBeSent() {
        gets["/admin/api/mail/accounts/4/messages/101/reply-preview"] = 200 to """{"to": [], "cc": [], "subject": "Re: Hi"}"""
        val vm = compose(MailComposeKind.Reply)
        assertTrue(vm.uiState.value.noReplyAddress)
        assertFalse(vm.uiState.value.canSend)
        vm.setText("x")
        vm.send()
        Thread.sleep(100)
        assertTrue(posts().isEmpty())
    }

    @Test
    fun aRefusedReplyPreviewIsNoReplyAddress() {
        gets["/admin/api/mail/accounts/4/messages/101/reply-preview"] =
            422 to """{"detail": {"code": "no_reply_address", "message": "This mail has no address to reply to."}}"""
        val vm = MailComposeViewModel(harness.repository(), 4L, MailComposeKind.ReplyAll, 101L, "INBOX")
        awaitUntil { !vm.uiState.value.loadingPreview }
        val state = vm.uiState.value
        assertTrue(state.noReplyAddress)
        assertNull(state.previewError)
        assertTrue(state.replyTo.isEmpty())
        assertFalse(state.canSend)
        vm.setText("x")
        vm.send()
        Thread.sleep(100)
        assertTrue(posts().isEmpty())
    }

    @Test
    fun aPreviewForAGoneMailShowsOriginalGone() {
        gets["/admin/api/mail/accounts/4/messages/101/reply-preview"] =
            404 to """{"detail": {"code": "original_gone", "message": "That mail is no longer in the mailbox."}}"""
        val vm = MailComposeViewModel(harness.repository(), 4L, MailComposeKind.Reply, 101L, "INBOX")
        awaitUntil { !vm.uiState.value.loadingPreview }
        assertEquals("That mail is no longer in the mailbox.", vm.uiState.value.previewError)
        assertFalse(vm.uiState.value.noReplyAddress)
        assertFalse(vm.uiState.value.canSend)
    }

    @Test
    fun aPreviewForAnUnavailableAccountSaysSo() {
        gets["/admin/api/mail/accounts/4/messages/101/reply-preview"] = 404 to """{"detail": "Mail account not found"}"""
        val vm = MailComposeViewModel(harness.repository(), 4L, MailComposeKind.Reply, 101L, "INBOX")
        awaitUntil { !vm.uiState.value.loadingPreview }
        assertEquals("That mail account is not available.", vm.uiState.value.previewError)
        assertFalse(vm.uiState.value.noReplyAddress)
        assertFalse(vm.uiState.value.canSend)
    }

    @Test
    fun generateReplyDraftsIntoTheTextAndSendsOnlyAfterConfirmation() {
        val vm = compose(MailComposeKind.Reply)
        post = 200 to """{"text": "Hi Ada,\n\nFriday works.\n\nIce", "model_name": "m", "latency_ms": 12}"""
        vm.setGuidance("  say Friday works ")
        vm.generate()
        awaitUntil { !vm.uiState.value.drafting && vm.uiState.value.generated }

        val (draft, raw) = posts().single()
        assertEquals("/admin/api/mail/accounts/4/messages/101/draft-reply", draft.url.encodedPath)
        val body = bodyOf(raw)
        assertEquals(JsonPrimitive("INBOX"), body["folder"])
        assertEquals(JsonPrimitive("say Friday works"), body["instruction"])
        assertEquals("Hi Ada,\n\nFriday works.\n\nIce", vm.uiState.value.text)

        // A Postmaster-written text asks first: the tap opens the confirmation and sends nothing.
        post = 201 to mailTriageFixture("mail_sent.json")
        vm.requestSend()
        assertTrue(vm.uiState.value.confirming)
        Thread.sleep(100)
        assertEquals(1, posts().size)

        vm.cancelConfirm()
        assertFalse(vm.uiState.value.confirming)
        vm.requestSend()
        vm.confirmSend()
        vm.awaitSendDone()
        val (send, sendRaw) = posts().last()
        assertEquals("/admin/api/mail/accounts/4/send", send.url.encodedPath)
        assertEquals(JsonPrimitive("Hi Ada,\n\nFriday works.\n\nIce"), bodyOf(sendRaw)["text"])
        assertNull(bodyOf(sendRaw)["to"])
        assertNotNull(vm.uiState.value.sent)
    }

    @Test
    fun generateOnOpenWritesTheFirstDraftOnce() {
        post = 200 to """{"text": "Drafted."}"""
        val vm =
            MailComposeViewModel(harness.repository(), 4L, MailComposeKind.ReplyAll, 101L, "INBOX", generateOnOpen = true)
        awaitUntil { vm.uiState.value.generated && !vm.uiState.value.drafting }
        assertEquals("Drafted.", vm.uiState.value.text)
        val drafts =
            posts().filter {
                it.first.url.encodedPath
                    .endsWith("draft-reply")
            }
        assertEquals(1, drafts.size)
        assertEquals(JsonPrimitive(true), bodyOf(drafts.single().second)["reply_all"])
    }

    @Test
    fun generateShowsComposeFailedAndKeepsTheText() {
        val vm = compose(MailComposeKind.Reply)
        vm.setText("My own words")
        post = 503 to """{"detail": {"code": "compose_failed", "message": "upstream said something"}}"""
        vm.generate()
        awaitUntil { !vm.uiState.value.drafting && vm.uiState.value.draftError != null }
        assertEquals("Postmaster could not write a reply. Try again or write it yourself.", vm.uiState.value.draftError)
        assertEquals("My own words", vm.uiState.value.text)
        assertFalse(vm.uiState.value.generated)
    }

    @Test
    fun aNewMailCannotGenerate() {
        val vm = compose(MailComposeKind.New)
        assertFalse(vm.uiState.value.canGenerate)
        vm.generate()
        Thread.sleep(100)
        assertTrue(posts().isEmpty())
    }

    @Test
    fun sentListLoadsAndPagesByBeforeId() {
        gets["/admin/api/mail/sent"] = 200 to mailTriageFixture("mail_sent_list.json")
        val vm = MailSentViewModel(harness.repository(), pageSize = 3)
        awaitUntil { !vm.uiState.value.loading }
        assertEquals(3, vm.uiState.value.rows.size)
        assertTrue(vm.uiState.value.hasMore)

        gets["/admin/api/mail/sent"] = 200 to "[]"
        vm.loadMore()
        awaitUntil { !vm.uiState.value.loadingMore && !vm.uiState.value.hasMore }
        val last = synchronized(seen) { seen.last().first }
        assertEquals("3", last.url.queryParameter("limit"))
        assertEquals(
            vm.uiState.value.rows
                .last()
                .id
                .toString(),
            last.url.queryParameter("before_id"),
        )

        vm.toggle(501L)
        assertEquals(501L, vm.uiState.value.openId)
        vm.toggle(501L)
        assertNull(vm.uiState.value.openId)
    }
}
