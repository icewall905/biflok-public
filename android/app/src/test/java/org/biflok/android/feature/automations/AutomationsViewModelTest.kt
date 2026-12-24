package org.biflok.android.feature.automations

import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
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

class AutomationsViewModelTest {
    @get:Rule
    val mainDispatcherRule = AutomationsMainDispatcherRule()

    private lateinit var harness: AutomationsTestHarness

    @Before
    fun setUp() {
        harness = AutomationsTestHarness()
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

    @Test
    fun listLoadsAndSortsAutomations() =
        runBlocking {
            harness.enqueueFixture("automations_list.json")

            val viewModel = AutomationsViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }

            val state = viewModel.uiState.value
            assertNull(state.error)
            assertFalse(state.refreshing)
            assertEquals(listOf(13L, 11L, 12L), state.automations.map { it.id })
            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/automations", request.url.encodedPath)
        }

    @Test
    fun listErrorShowsErrorAndRetryLoads() =
        runBlocking {
            harness.enqueueFixture("error_500.json", code = 500)
            val viewModel = AutomationsViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }

            assertEquals("Database unavailable", viewModel.uiState.value.error)
            val failed = viewModel.uiState.value
            assertTrue(failed.automations.isEmpty())

            harness.enqueueFixture("automations_list.json")
            viewModel.retry()
            waitUntil { viewModel.uiState.value.automations.size == 3 }

            assertNull(viewModel.uiState.value.error)
            assertEquals(3, viewModel.uiState.value.automations.size)
        }

    @Test
    fun listRefreshFailureKeepsSnapshotAndMarksStale() =
        runBlocking {
            harness.enqueueFixture("automations_list.json")
            val viewModel = AutomationsViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            harness.takeRequest()

            harness.enqueueFixture("error_500.json", code = 500)
            viewModel.refresh()
            waitUntil { !viewModel.uiState.value.refreshing && viewModel.uiState.value.error != null }

            assertEquals("Database unavailable", viewModel.uiState.value.error)
            assertTrue(viewModel.uiState.value.stale)
            assertEquals(3, viewModel.uiState.value.automations.size)
        }

    @Test
    fun detailLoadsDetailThenRunsPage() =
        runBlocking {
            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("automation_runs.json")

            val viewModel = AutomationDetailViewModel(harness.repository(), "11")
            waitUntil {
                val state = viewModel.uiState.value
                !state.loading && state.runsPaged && !state.runsLoading
            }

            val state = viewModel.uiState.value
            assertNull(state.error)
            assertEquals("Release watch", state.automation?.title)
            assertEquals("active", state.automation?.status)
            assertEquals(listOf(502L, 501L), state.runs.map { it.id })
            assertTrue(state.runsMore)

            val detailRequest = harness.takeRequest()
            assertEquals("GET", detailRequest.method)
            assertEquals("/admin/api/hive/automations/11", detailRequest.url.encodedPath)
            val runsRequest = harness.takeRequest()
            assertEquals("/admin/api/hive/automations/11/runs", runsRequest.url.encodedPath)
            assertEquals("30", runsRequest.url.queryParameter("limit"))
        }

    @Test
    fun detailErrorShowsMessageAndRetryRecovers() =
        runBlocking {
            harness.enqueueFixture("error_403.json", code = 403)
            val viewModel = AutomationDetailViewModel(harness.repository(), "11")
            waitUntil { !viewModel.uiState.value.loading }

            assertEquals("Administrator access required", viewModel.uiState.value.error)
            assertNull(viewModel.uiState.value.automation)

            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("automation_runs.json")
            viewModel.retry()
            waitUntil { !viewModel.uiState.value.loading && viewModel.uiState.value.runsPaged }

            assertNull(viewModel.uiState.value.error)
            val recovered = viewModel.uiState.value
            assertEquals("Release watch", recovered.automation?.title)
        }

    @Test
    fun runsFailureKeepsDetailRunsAndRetryRunsLoadsPage() =
        runBlocking {
            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("error_500.json", code = 500)
            val viewModel = AutomationDetailViewModel(harness.repository(), "11")
            waitUntil { !viewModel.uiState.value.loading && viewModel.uiState.value.runsError != null }

            val failed = viewModel.uiState.value
            assertEquals("Database unavailable", failed.runsError)
            assertEquals(listOf(501L), failed.runs.map { it.id })
            assertFalse(failed.runsPaged)
            assertEquals(2, harness.server.requestCount)
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("automation_runs.json")
            viewModel.retryRuns()
            waitUntil { viewModel.uiState.value.runsPaged && !viewModel.uiState.value.runsLoading }

            assertNull(viewModel.uiState.value.runsError)
            val recovered = viewModel.uiState.value
            assertEquals(listOf(502L, 501L), recovered.runs.map { it.id })
            val retryRequest = harness.takeRequest()
            assertEquals("/admin/api/hive/automations/11/runs", retryRequest.url.encodedPath)
        }

    @Test
    fun olderRunsPageAppendsAndSendsBefore() =
        runBlocking {
            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("automation_runs.json")
            val viewModel = AutomationDetailViewModel(harness.repository(), "11")
            waitUntil { viewModel.uiState.value.runsPaged && !viewModel.uiState.value.runsLoading }
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("automation_runs_more.json")
            viewModel.loadMoreRuns()
            waitUntil { !viewModel.uiState.value.runsLoading && !viewModel.uiState.value.runsMore }

            val paged = viewModel.uiState.value
            assertEquals(listOf(502L, 501L, 500L), paged.runs.map { it.id })
            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/automations/11/runs", request.url.encodedPath)
            assertEquals("501", request.url.queryParameter("before"))
        }

    @Test
    fun pauseSendsConfirmedActionThenReloadsAndNotices() =
        runBlocking {
            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("automation_runs.json")
            val viewModel = AutomationDetailViewModel(harness.repository(), "11")
            waitUntil { viewModel.uiState.value.runsPaged && !viewModel.uiState.value.runsLoading }
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("pause.json")
            harness.enqueueFixture("automation_detail_paused.json")
            harness.enqueueFixture("automation_runs.json")
            viewModel.perform(AutomationAction.Pause)
            waitUntil {
                val state = viewModel.uiState.value
                state.action == null &&
                    state.notice != null &&
                    state.automation?.status == "paused" &&
                    state.runsPaged &&
                    !state.runsLoading
            }

            val state = viewModel.uiState.value
            assertEquals("Paused. It won't run until you resume it.", state.notice)
            assertNull(state.actionError)
            val pauseRequest = harness.takeRequest()
            assertEquals("POST", pauseRequest.method)
            assertEquals("/admin/api/hive/automations/11/pause", pauseRequest.url.encodedPath)
            val body =
                BiflokJson.parseToJsonElement(checkNotNull(pauseRequest.body).utf8())
                    as kotlinx.serialization.json.JsonObject
            assertEquals(kotlinx.serialization.json.JsonPrimitive(2), body["base_rev"])
            val reloadDetail = harness.takeRequest()
            assertEquals("/admin/api/hive/automations/11", reloadDetail.url.encodedPath)
            val reloadRuns = harness.takeRequest()
            assertEquals("/admin/api/hive/automations/11/runs", reloadRuns.url.encodedPath)
        }

    @Test
    fun runNowSendsEmptyBodyThenReloadsAndNotices() =
        runBlocking {
            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("automation_runs.json")
            val viewModel = AutomationDetailViewModel(harness.repository(), "11")
            waitUntil { viewModel.uiState.value.runsPaged && !viewModel.uiState.value.runsLoading }
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("run_now.json")
            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("automation_runs.json")
            viewModel.perform(AutomationAction.RunNow)
            waitUntil {
                val state = viewModel.uiState.value
                state.action == null &&
                    state.notice != null &&
                    state.runsPaged &&
                    !state.runsLoading &&
                    harness.server.requestCount == 5
            }

            assertEquals("Started. The run shows up below when it finishes.", viewModel.uiState.value.notice)
            val runRequest = harness.takeRequest()
            assertEquals("POST", runRequest.method)
            assertEquals("/admin/api/hive/automations/11/run-now", runRequest.url.encodedPath)
            val body =
                BiflokJson.parseToJsonElement(checkNotNull(runRequest.body).utf8()) as kotlinx.serialization.json.JsonObject
            assertTrue(body.isEmpty())
        }

    @Test
    fun resumeSendsBaseRevAndNotices() =
        runBlocking {
            harness.enqueueFixture("automation_detail_paused.json")
            harness.enqueueFixture("automation_runs.json")
            val viewModel = AutomationDetailViewModel(harness.repository(), "11")
            waitUntil { viewModel.uiState.value.runsPaged && !viewModel.uiState.value.runsLoading }
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("resume.json")
            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("automation_runs.json")
            viewModel.perform(AutomationAction.Resume)
            waitUntil {
                val state = viewModel.uiState.value
                state.action == null &&
                    state.notice != null &&
                    state.automation?.status == "active" &&
                    state.runsPaged &&
                    !state.runsLoading
            }

            assertEquals("Resumed.", viewModel.uiState.value.notice)
            val resumeRequest = harness.takeRequest()
            assertEquals("POST", resumeRequest.method)
            assertEquals("/admin/api/hive/automations/11/resume", resumeRequest.url.encodedPath)
            val body =
                BiflokJson.parseToJsonElement(checkNotNull(resumeRequest.body).utf8())
                    as kotlinx.serialization.json.JsonObject
            assertEquals(kotlinx.serialization.json.JsonPrimitive(3), body["base_rev"])
        }

    @Test
    fun actionConflictShowsMessageAndKeepsLoadedAutomation() =
        runBlocking {
            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("automation_runs.json")
            val viewModel = AutomationDetailViewModel(harness.repository(), "11")
            waitUntil { viewModel.uiState.value.runsPaged && !viewModel.uiState.value.runsLoading }
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("error_409.json", code = 409)
            viewModel.perform(AutomationAction.Pause)
            waitUntil {
                val state = viewModel.uiState.value
                state.action == null && state.actionError != null
            }

            val state = viewModel.uiState.value
            assertEquals("Someone changed this since the page loaded. Reload and try again.", state.actionError)
            assertNull(state.notice)
            assertEquals("active", state.automation?.status)
            assertEquals(2, state.automation?.rev)
            assertEquals(3, harness.server.requestCount)
            val pauseRequest = harness.takeRequest()
            assertEquals("/admin/api/hive/automations/11/pause", pauseRequest.url.encodedPath)
        }

    @Test
    fun actionValidationErrorShowsMessage() =
        runBlocking {
            harness.enqueueFixture("automation_detail.json")
            harness.enqueueFixture("automation_runs.json")
            val viewModel = AutomationDetailViewModel(harness.repository(), "11")
            waitUntil { viewModel.uiState.value.runsPaged && !viewModel.uiState.value.runsLoading }
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("error_422.json", code = 422)
            viewModel.perform(AutomationAction.RunNow)
            waitUntil { viewModel.uiState.value.actionError != null && viewModel.uiState.value.action == null }

            assertEquals("This automation needs an active bee.", viewModel.uiState.value.actionError)
            val failed = viewModel.uiState.value
            assertNotNull(failed.automation)
            assertEquals("active", failed.automation?.status)
        }
}
