package org.biflok.android.feature.mailtriage

import app.cash.turbine.test
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import mockwebserver3.MockResponse
import org.biflok.android.core.json.BiflokJson
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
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

private fun MailMessageViewModel.awaitReady() =
    awaitUntil {
        val state = uiState.value
        !state.loading && !state.refreshing
    }

@OptIn(ExperimentalCoroutinesApi::class)
class MailMessageViewModelTest {
    private lateinit var harness: MailTriageTestHarness

    @get:Rule
    val dispatcherRule = MailTriageMainDispatcherRule()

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
    fun loadsTheDetailWithoutMarkingAnythingRead() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail.json")
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 101L, folder = "INBOX")
            vm.awaitReady()

            val state = vm.uiState.value
            assertFalse(state.loading)
            assertNull(state.error)
            val message = checkNotNull(state.message)
            assertEquals(101L, message.uid)
            assertEquals("Lunch on Friday?", message.subject)
            assertEquals("Ada <ada@example.net>", message.from)
            assertEquals("Are you free for lunch on Friday? Ada", message.text)
            assertEquals(2, message.attachments.size)
            assertTrue(message.unread)
            assertEquals(9001L, message.triage?.itemId)

            // Reading never marks read (02 §2.3 PEEK): exactly one request, the GET detail.
            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/101", request.url.encodedPath)
            assertEquals("INBOX", request.url.queryParameter("folder"))
            assertNull(harness.server.takeRequest(200, TimeUnit.MILLISECONDS))
        }

    @Test
    fun markReadPostsSeenAndUpdatesTheState() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail.json")
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 101L, folder = "INBOX")
            vm.awaitReady()
            harness.takeRequest()
            assertTrue(checkNotNull(vm.uiState.value.message).unread)

            harness.enqueueFixture("mail_seen.json")
            vm.setSeen(true)
            awaitUntil { !vm.uiState.value.seenRunning }

            // The seen answer's unread updates the shown message.
            assertFalse(checkNotNull(vm.uiState.value.message).unread)
            assertNull(vm.uiState.value.seenError)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/101/seen", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals(JsonPrimitive("INBOX"), body["folder"])
            assertEquals(JsonPrimitive(true), body["seen"])
        }

    @Test
    fun markUnreadPostsSeenFalse() =
        runBlocking {
            // A message that is already read.
            harness.enqueueJson(200, mailTriageFixture("mail_message_detail.json").replace("\"unread\": true", "\"unread\": false"))
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 101L, folder = "INBOX")
            vm.awaitReady()
            harness.takeRequest()
            assertFalse(checkNotNull(vm.uiState.value.message).unread)

            harness.enqueueJson(200, """{"unread": true}""")
            vm.setSeen(false)
            awaitUntil { !vm.uiState.value.seenRunning }

            assertTrue(checkNotNull(vm.uiState.value.message).unread)
            val body = bodyOf(harness.takeRequest())
            assertEquals(JsonPrimitive("INBOX"), body["folder"])
            assertEquals(JsonPrimitive(false), body["seen"])
        }

    @Test
    fun seenFailureKeepsTheMessageAndShowsTheError() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail.json")
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 101L, folder = "INBOX")
            vm.awaitReady()
            harness.takeRequest()

            harness.enqueueJson(500, """{"detail":"boom"}""")
            vm.setSeen(true)
            awaitUntil { !vm.uiState.value.seenRunning }

            val state = vm.uiState.value
            assertEquals("boom", state.seenError)
            // The flag did not change: the message still shows unread.
            assertTrue(checkNotNull(state.message).unread)
        }

    @Test
    fun notFoundSaysTheMailIsGone() =
        runBlocking {
            harness.enqueueJson(
                404,
                """{"detail": {"code": "original_gone", "message": "That mail is no longer in the mailbox."}}""",
            )
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 999L, folder = "INBOX")
            vm.awaitReady()

            val state = vm.uiState.value
            assertTrue(state.notFound)
            assertNull(state.message)
            assertEquals("That mail is no longer in the mailbox.", state.error)
        }

    @Test
    fun anUncodedNotFoundIsTheAccountNotTheMail() =
        runBlocking {
            // The server's own text for an account that is not the caller's (D9): no fixed code.
            harness.enqueueJson(404, """{"detail": "Mail account not found"}""")
            val vm = MailMessageViewModel(harness.repository(), accountId = 9L, uid = 101L, folder = "INBOX")
            vm.awaitReady()

            val state = vm.uiState.value
            assertFalse(state.notFound)
            assertNull(state.message)
            assertEquals("That mail account is not available.", state.error)
        }

    @Test
    fun downloadAttachmentFetchesTheBytesAndEmitsThem() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail.json")
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 101L, folder = "INBOX")
            vm.awaitReady()
            harness.takeRequest()

            harness.server.enqueue(
                MockResponse
                    .Builder()
                    .code(200)
                    .addHeader("Content-Type", "application/octet-stream")
                    .body("PDF-BYTES")
                    .build(),
            )
            vm.downloads.test {
                vm.downloadAttachment(1)
                val download = awaitItem()
                assertEquals(1, download.index)
                assertEquals("menu.pdf", download.filename)
                assertEquals("application/pdf", download.contentType)
                assertEquals("PDF-BYTES", download.bytes.decodeToString())
                cancelAndIgnoreRemainingEvents()
            }
            awaitUntil { vm.uiState.value.downloadingIndex == null }
            assertNull(vm.uiState.value.downloadError)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/101/attachments/1", request.url.encodedPath)
            assertEquals("INBOX", request.url.queryParameter("folder"))
        }

    @Test
    fun downloadFailureShowsTheError() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail.json")
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 101L, folder = "INBOX")
            vm.awaitReady()
            harness.takeRequest()

            harness.enqueueJson(500, """{"detail":"boom"}""")
            vm.downloadAttachment(2)
            awaitUntil { vm.uiState.value.downloadingIndex == null && vm.uiState.value.downloadError != null }

            assertEquals("boom", vm.uiState.value.downloadError)
        }

    @Test
    fun archiveMovesTheMessageAndTellsTheMailbox() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail.json")
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 101L, folder = "INBOX", folderKind = "inbox")
            vm.awaitReady()
            harness.takeRequest()

            harness.enqueueJson(200, """{"moved_to": "Archive", "deleted": false}""")
            vm.filed.test {
                vm.file(MailFileAction.Archive)
                val done = awaitItem()
                assertEquals(MailFiled(101L, "INBOX", "Archived"), done)
            }
            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/101/move", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals(JsonPrimitive("INBOX"), body["folder"])
            assertEquals(JsonPrimitive("archive"), body["to"])
            assertNull(vm.uiState.value.filing)
        }

    @Test
    fun deleteThatCanOnlyBePermanentAsksFirst() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail.json")
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 101L, folder = "INBOX")
            vm.awaitReady()
            harness.takeRequest()

            harness.enqueueJson(409, """{"detail": {"code": "confirm_permanent", "message": "This deletes the message for good."}}""")
            vm.file(MailFileAction.Delete)
            awaitUntil { vm.uiState.value.confirmDeleteForever }
            assertEquals(JsonPrimitive(false), bodyOf(harness.takeRequest())["permanent"] ?: JsonPrimitive(false))

            harness.enqueueJson(200, """{"moved_to": null, "deleted": true}""")
            vm.filed.test {
                vm.confirmDeleteForever()
                assertEquals("Deleted for good", awaitItem().notice)
            }
            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/101/delete", request.url.encodedPath)
            assertEquals(JsonPrimitive(true), bodyOf(request)["permanent"])
        }

    @Test
    fun deleteInsideTrashAsksBeforeAnyCall() =
        runBlocking {
            harness.enqueueFixture("mail_message_detail.json")
            val vm = MailMessageViewModel(harness.repository(), accountId = 4L, uid = 101L, folder = "Trash", folderKind = "trash")
            vm.awaitReady()
            harness.takeRequest()
            vm.file(MailFileAction.Delete)
            assertTrue(vm.uiState.value.confirmDeleteForever)
            vm.cancelDeleteForever()
            assertFalse(vm.uiState.value.confirmDeleteForever)
            assertNull(harness.server.takeRequest(200, TimeUnit.MILLISECONDS))
        }
}
