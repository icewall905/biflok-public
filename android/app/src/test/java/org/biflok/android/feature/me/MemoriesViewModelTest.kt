package org.biflok.android.feature.me

import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.biflok.android.core.json.BiflokJson
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test

class MemoriesViewModelTest {
    @get:Rule
    val mainDispatcherRule = MeMainDispatcherRule()

    private lateinit var harness: MeTestHarness

    @Before
    fun setUp() {
        harness = MeTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    private suspend fun waitUntil(
        timeoutMillis: Long = 5_000L,
        condition: () -> Boolean,
    ) {
        withTimeout(timeoutMillis) {
            while (!condition()) delay(10L)
        }
    }

    private suspend fun loadedPending(viewModel: MemoriesViewModel) {
        harness.enqueueFixture("memories_pending.json")
        viewModel.selectTab(MemoryTab.Pending)
        waitUntil {
            val state = viewModel.uiState.value
            !state.loading && state.tab == MemoryTab.Pending && state.memories.size == 2
        }
    }

    private fun bodyOf(request: mockwebserver3.RecordedRequest) =
        BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject

    @Test
    fun initialLoadUsesActiveStatusQuery() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")

            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }

            val state = viewModel.uiState.value
            assertNull(state.error)
            assertEquals(MemoryTab.Active, state.tab)
            assertEquals(listOf(101L, 102L), state.memories.map { it.id })
            assertEquals("Prefers tea over coffee in the afternoon.", state.memories.first().content)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/me/memories", request.url.encodedPath)
            assertEquals("active", request.url.queryParameter("status"))
        }

    @Test
    fun selectingPendingTabLoadsPendingStatus() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")
            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            val activeRequest = harness.takeRequest()
            assertEquals("active", activeRequest.url.queryParameter("status"))

            harness.enqueueFixture("memories_pending.json")
            viewModel.selectTab(MemoryTab.Pending)
            waitUntil {
                val state = viewModel.uiState.value
                !state.loading && state.tab == MemoryTab.Pending && state.memories.size == 2
            }

            val pendingState = viewModel.uiState.value
            assertEquals(listOf(301L, 302L), pendingState.memories.map { it.id })
            val pendingRequest = harness.takeRequest()
            assertEquals("GET", pendingRequest.method)
            assertEquals("/admin/api/me/memories", pendingRequest.url.encodedPath)
            assertEquals("pending", pendingRequest.url.queryParameter("status"))
        }

    @Test
    fun loadErrorShowsMessageAndRetryRecovers() =
        runBlocking {
            harness.enqueueFixture("error_500.json", code = 500)
            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }

            val failed = viewModel.uiState.value
            assertEquals("Database unavailable", failed.error)
            assertTrue(failed.memories.isEmpty())

            harness.enqueueFixture("memories_active.json")
            viewModel.retry()
            waitUntil { viewModel.uiState.value.memories.size == 2 && viewModel.uiState.value.error == null }

            val recovered = viewModel.uiState.value
            assertEquals(listOf(101L, 102L), recovered.memories.map { it.id })
        }

    @Test
    fun refreshFailureKeepsSnapshotAndShowsInlineError() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")
            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            harness.takeRequest()

            harness.enqueueFixture("error_500.json", code = 500)
            viewModel.refresh()
            waitUntil { !viewModel.uiState.value.refreshing && viewModel.uiState.value.error != null }

            assertEquals("Database unavailable", viewModel.uiState.value.error)
            assertEquals(2, viewModel.uiState.value.memories.size)
        }

    @Test
    fun approveSendsExactBodyRemovesRowAndReloads() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")
            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            harness.takeRequest()
            loadedPending(viewModel)
            harness.takeRequest()

            val list = viewModel.uiState.value.memories
            val memory = list.first()
            harness.enqueueFixture("memory_approve.json")
            harness.enqueueFixture("memories_pending_after_approve.json")
            viewModel.approve(memory)
            waitUntil {
                val state = viewModel.uiState.value
                state.action == null &&
                    state.notice != null &&
                    state.memories.size == 1 &&
                    state.memories.single().updatedAt == "2026-12-16T09:00:00Z"
            }

            val state = viewModel.uiState.value
            assertEquals("Kept. It is a memory now.", state.notice)
            assertNull(state.actionError)
            assertEquals(listOf(302L), state.memories.map { it.id })
            assertEquals("2026-12-16T09:00:00Z", state.memories.single().updatedAt)

            val approveRequest = harness.takeRequest()
            assertEquals("POST", approveRequest.method)
            assertEquals("/admin/api/me/memories/approve", approveRequest.url.encodedPath)
            val body = bodyOf(approveRequest)
            assertEquals(JsonPrimitive(301), body["memory_id"])
            assertEquals(JsonPrimitive("2026-12-16T08:15:00Z"), body["updated_at"])
            val reloadRequest = harness.takeRequest()
            assertEquals("GET", reloadRequest.method)
            assertEquals("/admin/api/me/memories", reloadRequest.url.encodedPath)
            assertEquals("pending", reloadRequest.url.queryParameter("status"))
        }

    @Test
    fun rejectSendsExactBodyRemovesRowAndReloads() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")
            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            harness.takeRequest()
            loadedPending(viewModel)
            harness.takeRequest()

            val pending = viewModel.uiState.value.memories
            val memory = pending.first { it.id == 302L }
            harness.enqueueFixture("memory_reject.json")
            harness.enqueueFixture("memories_pending_after_reject.json")
            viewModel.reject(memory)
            waitUntil {
                val state = viewModel.uiState.value
                state.action == null &&
                    state.notice != null &&
                    state.memories.size == 1 &&
                    state.memories.single().updatedAt == "2026-12-16T09:05:00Z"
            }

            val state = viewModel.uiState.value
            assertEquals("Rejected. It stays out of the way.", state.notice)
            assertEquals(listOf(301L), state.memories.map { it.id })
            assertEquals("2026-12-16T09:05:00Z", state.memories.single().updatedAt)

            val rejectRequest = harness.takeRequest()
            assertEquals("POST", rejectRequest.method)
            assertEquals("/admin/api/me/memories/reject", rejectRequest.url.encodedPath)
            val body = bodyOf(rejectRequest)
            assertEquals(JsonPrimitive(302), body["memory_id"])
            assertEquals(JsonPrimitive("2026-12-16T06:00:00Z"), body["updated_at"])
            assertEquals("pending", harness.takeRequest().url.queryParameter("status"))
        }

    @Test
    fun forgetSendsExactBodyRemovesRowAndReloads() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")
            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            harness.takeRequest()

            val active = viewModel.uiState.value.memories
            val memory = active.first { it.id == 101L }
            harness.enqueueFixture("memory_forget.json")
            harness.enqueueFixture("memories_active_after_forget.json")
            viewModel.forget(memory)
            waitUntil {
                val state = viewModel.uiState.value
                state.action == null &&
                    state.notice != null &&
                    state.memories.size == 1 &&
                    state.memories.single().updatedAt == "2026-12-16T09:10:00Z"
            }

            val state = viewModel.uiState.value
            assertEquals("Forgotten.", state.notice)
            assertEquals(listOf(102L), state.memories.map { it.id })
            assertEquals("2026-12-16T09:10:00Z", state.memories.single().updatedAt)

            val forgetRequest = harness.takeRequest()
            assertEquals("POST", forgetRequest.method)
            assertEquals("/admin/api/me/memories/forget", forgetRequest.url.encodedPath)
            val body = bodyOf(forgetRequest)
            assertEquals(JsonPrimitive(101), body["memory_id"])
            assertEquals(JsonPrimitive("2026-12-16T07:30:00Z"), body["updated_at"])
            val reloadRequest = harness.takeRequest()
            assertEquals("/admin/api/me/memories", reloadRequest.url.encodedPath)
            assertEquals("active", reloadRequest.url.queryParameter("status"))
        }

    @Test
    fun actionConflictShowsMessageReloadsListAndUsesFreshRevision() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")
            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            harness.takeRequest()

            val list = viewModel.uiState.value.memories
            val memory = list.first()
            harness.enqueueFixture("error_409.json", code = 409)
            harness.enqueueFixture("memories_active_reloaded.json")
            viewModel.forget(memory)
            waitUntil {
                val state = viewModel.uiState.value
                state.action == null &&
                    state.actionError != null &&
                    state.memories.size == 2 &&
                    state.memories.first().updatedAt == "2026-12-16T09:45:00Z"
            }

            val state = viewModel.uiState.value
            assertEquals("Reload this memory before saving", state.actionError)
            assertNull(state.notice)
            assertEquals(listOf(101L, 102L), state.memories.map { it.id })
            assertEquals(3, harness.server.requestCount)

            val conflictRequest = harness.takeRequest()
            assertEquals("POST", conflictRequest.method)
            assertEquals("/admin/api/me/memories/forget", conflictRequest.url.encodedPath)
            assertEquals(
                JsonPrimitive("2026-12-16T07:30:00Z"),
                bodyOf(conflictRequest)["updated_at"],
            )
            val reloadRequest = harness.takeRequest()
            assertEquals("GET", reloadRequest.method)
            assertEquals("/admin/api/me/memories", reloadRequest.url.encodedPath)
            assertEquals("active", reloadRequest.url.queryParameter("status"))

            val reloaded = state.memories.first { it.id == 101L }
            harness.enqueueFixture("memory_forget.json")
            harness.enqueueFixture("memories_active_after_forget.json")
            viewModel.forget(reloaded)
            waitUntil {
                val current = viewModel.uiState.value
                current.action == null &&
                    current.notice != null &&
                    current.memories.singleOrNull()?.id == 102L &&
                    current.memories.single().updatedAt == "2026-12-16T09:10:00Z"
            }

            val retryRequest = harness.takeRequest()
            assertEquals("POST", retryRequest.method)
            assertEquals(
                JsonPrimitive("2026-12-16T09:45:00Z"),
                bodyOf(retryRequest)["updated_at"],
            )
            assertEquals("active", harness.takeRequest().url.queryParameter("status"))
        }

    @Test
    fun rememberPostsContentAndCategoryThenReloads() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")
            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            harness.takeRequest()

            harness.enqueueRaw(201, """{"id":103,"category":"preference","content":"I take my coffee black"}""")
            // The reload answers with no memories, so the test can see it land before it ends.
            harness.enqueueRaw(200, "[]")
            viewModel.openDraft()
            viewModel.onDraftChange("  I take my coffee black ", "preference")
            viewModel.saveDraft()
            waitUntil { viewModel.uiState.value.draft == null }

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/me/memories", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals("I take my coffee black", body["content"]?.toString()?.trim('"'))
            assertEquals("preference", body["category"]?.toString()?.trim('"'))
            assertEquals("Remembered.", viewModel.uiState.value.notice)
            waitUntil {
                viewModel.uiState.value.memories
                    .isEmpty()
            }
        }

    @Test
    fun rememberKeepsTheSheetOpenWithTheErrorWhenRefused() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")
            val viewModel = MemoriesViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            harness.takeRequest()

            harness.enqueueRaw(422, """{"detail":"Too long"}""")
            viewModel.openDraft()
            viewModel.onDraftChange("Something", "fact")
            viewModel.saveDraft()
            waitUntil {
                viewModel.uiState.value.draft
                    ?.error != null
            }
            assertEquals(
                false,
                viewModel.uiState.value.draft
                    ?.saving,
            )
        }
}
