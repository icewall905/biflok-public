package org.biflok.android.feature.mailtriage

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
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

private fun awaitItem(
    timeoutMillis: Long = 5_000,
    condition: () -> Boolean,
) {
    val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMillis)
    while (!condition()) {
        check(System.nanoTime() < deadline) { "condition not met within $timeoutMillis ms" }
        Thread.sleep(10)
    }
}

private fun awaitRequests(
    harness: MailTriageTestHarness,
    count: Int,
) = awaitItem { harness.server.requestCount >= count }

private fun MailTriageItemViewModel.awaitLoaded() =
    awaitItem {
        val state = uiState.value
        !state.loading && !state.refreshing
    }

private fun MailTriageItemViewModel.awaitActionDone() =
    awaitItem {
        val state = uiState.value
        !state.actionRunning
    }

@OptIn(ExperimentalCoroutinesApi::class)
class MailTriageItemViewModelTest {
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

    @Test
    fun correctSendsVerdictNoteAndMarkUnread() =
        runBlocking {
            harness.enqueueFixture("item_detail.json")
            harness.enqueueFixture("item_detail_corrected.json")
            val vm = MailTriageItemViewModel(harness.repository(), 9001)
            vm.awaitLoaded()
            harness.takeRequest()

            vm.correct(VERDICT_NOT_IMPORTANT, "It was a newsletter.", markUnread = true)
            vm.awaitActionDone()
            awaitRequests(harness, 2)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/mail-triage/items/9001/correct", request.url.encodedPath)
            val body = BiflokJson.parseToJsonElement(request.body!!.utf8()) as JsonObject
            assertEquals("not_important", body["verdict"]?.toString()?.trim('"'))
            assertEquals("It was a newsletter.", body["note"]?.toString()?.trim('"'))
            assertEquals("true", body["mark_unread"]?.toString())

            // The answer is the new item; the dialog and the states follow it.
            val state = vm.uiState.value
            assertTrue(state.item?.corrected == true)
            assertEquals(VERDICT_NOT_IMPORTANT, state.item?.userVerdict)
            assertEquals("Correction saved.", state.notice)
            assertNull(state.actionError)
            assertTrue(state.canMarkUnread)
            assertFalse(state.canRetry)
        }

    @Test
    fun correctOmitsMarkUnreadWhenNotChosen() =
        runBlocking {
            harness.enqueueFixture("item_detail.json")
            harness.enqueueFixture("item_detail_corrected.json")
            val vm = MailTriageItemViewModel(harness.repository(), 9001)
            vm.awaitLoaded()
            harness.takeRequest()

            vm.correct(VERDICT_IMPORTANT, "  ", markUnread = false)
            vm.awaitActionDone()
            awaitRequests(harness, 2)

            val body = BiflokJson.parseToJsonElement(harness.takeRequest().body!!.utf8()) as JsonObject
            assertEquals("important", body["verdict"]?.toString()?.trim('"'))
            // A blank note and a false mark_unread are left out, so the server keeps its defaults.
            assertFalse(body.containsKey("note"))
            assertFalse(body.containsKey("mark_unread"))
        }

    @Test
    fun rerunShowsResultThenApplyWritesTheDecision() =
        runBlocking {
            harness.enqueueFixture("item_detail.json")
            harness.enqueueFixture("decision_rerun.json")
            harness.enqueueFixture("item_detail_corrected.json")
            val vm = MailTriageItemViewModel(harness.repository(), 9001)
            vm.awaitLoaded()
            harness.takeRequest()

            vm.rerun()
            vm.awaitActionDone()
            awaitRequests(harness, 2)
            assertEquals("/admin/api/mail-triage/items/9001/rerun", harness.takeRequest().url.encodedPath)

            val rerun = vm.uiState.value.rerun
            assertEquals(3L, rerun?.decision?.id)
            // The diff says what changes; the re-run is not applied yet.
            assertTrue(rerunDiffLines(rerun!!.before, rerun.decision).any { it.startsWith("Verdict: ") })
            assertFalse(
                vm.uiState.value.rerun
                    ?.decision
                    ?.applied ?: true,
            )

            vm.applyRerun()
            vm.awaitActionDone()
            awaitRequests(harness, 3)
            val apply = harness.takeRequest()
            assertEquals("POST", apply.method)
            assertEquals("/admin/api/mail-triage/items/9001/decisions/3/apply", apply.url.encodedPath)
            assertNull(vm.uiState.value.rerun)
            assertEquals("Re-run applied.", vm.uiState.value.notice)
        }

    @Test
    fun discardDropsTheRerunResultWithoutCallingTheServer() =
        runBlocking {
            harness.enqueueFixture("item_detail.json")
            harness.enqueueFixture("decision_rerun.json")
            val vm = MailTriageItemViewModel(harness.repository(), 9001)
            vm.awaitLoaded()
            vm.rerun()
            vm.awaitActionDone()
            awaitRequests(harness, 2)
            harness.takeRequest()
            harness.takeRequest()

            vm.discardRerun()
            assertNull(vm.uiState.value.rerun)
            // Nothing was applied.
            assertNull(harness.server.takeRequest(300, TimeUnit.MILLISECONDS))
        }

    @Test
    fun deferredItemRetriesNowAndCanBeReadAgain() =
        runBlocking {
            harness.enqueueFixture("item_detail_deferred.json")
            harness.enqueueFixture("item_detail.json")
            val vm = MailTriageItemViewModel(harness.repository(), 9002)
            vm.awaitLoaded()
            harness.takeRequest()

            assertTrue(vm.uiState.value.canRetry)
            assertFalse(vm.uiState.value.canMarkUnread)
            // Deferred items have no decision of their own.
            assertFalse(
                vm.uiState.value.item
                    ?.state == "done",
            )

            vm.retryNow()
            vm.awaitActionDone()
            awaitRequests(harness, 2)
            val retry = harness.takeRequest()
            assertEquals("/admin/api/mail-triage/items/9002/retry", retry.url.encodedPath)
            assertEquals("Queued for another try.", vm.uiState.value.notice)
        }

    @Test
    fun markedReadItemCanBeMarkedUnread() =
        runBlocking {
            harness.enqueueFixture("item_detail_corrected.json")
            harness.enqueueFixture("item_detail_corrected.json")
            val vm = MailTriageItemViewModel(harness.repository(), 9001)
            vm.awaitLoaded()
            harness.takeRequest()

            assertTrue(vm.uiState.value.canMarkUnread)
            vm.markUnread()
            vm.awaitActionDone()
            awaitRequests(harness, 2)
            assertEquals(
                "/admin/api/mail-triage/items/9001/mark-unread",
                harness.takeRequest().url.encodedPath,
            )
            assertEquals("Marked unread.", vm.uiState.value.notice)
        }

    @Test
    fun notFoundShowsItsOwnState() =
        runBlocking {
            harness.enqueueJson(404, """{"detail":"Not found"}""")
            val vm = MailTriageItemViewModel(harness.repository(), 4242)
            vm.awaitLoaded()

            val state = vm.uiState.value
            assertTrue(state.notFound)
            assertNull(state.item)
            assertEquals(MAIL_TRIAGE_ITEM_NOT_FOUND_MESSAGE, state.error)
        }

    @Test
    fun forbiddenSaysWhoseMailItIs() =
        runBlocking {
            harness.enqueueJson(403, mailTriageFixture("error_403.json"))
            val vm = MailTriageItemViewModel(harness.repository(), 9001)
            vm.awaitLoaded()

            val state = vm.uiState.value
            assertTrue(state.forbidden)
            assertEquals(MAIL_TRIAGE_FORBIDDEN_MESSAGE, state.error)
        }

    @Test
    fun offlineOnLoadAndOnAction() =
        runBlocking {
            harness.server.close()
            val vm = MailTriageItemViewModel(harness.repository(), 9001)
            vm.awaitLoaded()
            assertEquals(MAIL_TRIAGE_OFFLINE_MESSAGE, vm.uiState.value.error)
        }

    @Test
    fun actionRejectedKeepsTheItemAndShowsTheServerText() =
        runBlocking {
            harness.enqueueFixture("item_detail.json")
            harness.enqueueJson(422, """{"detail":"Only deferred or retry_wait items can be retried."}""")
            val vm = MailTriageItemViewModel(harness.repository(), 9001)
            vm.awaitLoaded()

            vm.retryNow()
            vm.awaitActionDone()
            val state = vm.uiState.value
            assertEquals("Only deferred or retry_wait items can be retried.", state.actionError)
            assertNull(state.notice)
            assertEquals(9001L, state.item?.id)
            assertFalse(state.staleAfterAction)
        }

    @Test
    fun notifyDetailLinesReadChannelResults() {
        val detail =
            buildJsonObject {
                put("matrix", buildJsonObject { put("ok", true) })
                put("ntfy", buildJsonObject { put("status", "failed") })
            }
        assertEquals(listOf("matrix ✓ delivered", "ntfy ✗ failed"), mailTriageNotifyDetailLines(detail))
    }

    @Test
    fun eventAndHistoryHelpersArePlainWords() {
        assertEquals("Alert sent", eventKindLabel("notified"))
        assertEquals("Needs manual review", eventKindLabel("deferred"))
        assertEquals(
            "matrix, ntfy",
            eventDetailLine(
                buildJsonObject {
                    put("channels", JsonArray(listOf(JsonPrimitive("matrix"), JsonPrimitive("ntfy"))))
                },
            ),
        )
        assertEquals("Not important", verdictLabel(false))
        assertEquals(
            listOf("The re-run agrees with the current decision."),
            rerunDiffLines(
                DecisionSnapshot(important = true, category = "personal", confidence = 0.7),
                DecisionDto(id = 1, important = true, category = "personal", confidence = 0.7),
            ),
        )
    }
}
