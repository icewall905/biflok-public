package org.biflok.android.feature.hive

import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test

class BeeDetailViewModelTest {
    @get:Rule
    val mainDispatcherRule = HiveMainDispatcherRule()

    private lateinit var harness: HiveTestHarness

    @Before
    fun setUp() {
        harness = HiveTestHarness()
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

    private fun enqueueInitialDetail() {
        harness.enqueueFixture("bee.json")
        harness.enqueueFixture("bee_life.json")
        harness.enqueueFixture("bee_runs.json")
    }

    @Test
    fun loadFetchesBeeLifeAndRunsThenTabsLoadOnDemand() =
        runBlocking {
            enqueueInitialDetail()
            val viewModel = BeeDetailViewModel(harness.repository, "scout")
            waitUntil { !viewModel.uiState.value.loading && viewModel.uiState.value.runsLoaded && viewModel.uiState.value.lifeLoaded }

            val loaded = viewModel.uiState.value
            assertNull(loaded.error)
            assertEquals("Scout", loaded.bee?.name)
            assertEquals("curious", loaded.life?.mood)
            assertEquals(2, loaded.runs.size)
            assertTrue(loaded.runsMore)
            assertEquals(BeeTab.Runs, loaded.selectedTab)

            assertEquals(
                "/admin/api/hive/bees/scout",
                harness.server
                    .takeRequest()
                    .url.encodedPath,
            )
            assertEquals(
                "/admin/api/hive/bees/scout/life",
                harness.server
                    .takeRequest()
                    .url.encodedPath,
            )
            assertEquals(
                "/admin/api/hive/bees/scout/runs",
                harness.server
                    .takeRequest()
                    .url.encodedPath,
            )

            viewModel.selectTab(BeeTab.Journal)
            assertEquals(BeeTab.Journal, viewModel.uiState.value.selectedTab)
            delay(100L)
            assertEquals(3, harness.server.requestCount)

            harness.enqueueFixture("automations_bee.json")
            viewModel.selectTab(BeeTab.Automations)
            waitUntil { viewModel.uiState.value.automationsLoaded }
            assertEquals(2, viewModel.uiState.value.automations.size)
            val automationsRequest = harness.server.takeRequest()
            assertEquals("/admin/api/hive/automations", automationsRequest.url.encodedPath)
            assertEquals("scout", automationsRequest.url.queryParameter("bee"))

            harness.enqueueFixture("bee_history.json")
            viewModel.selectTab(BeeTab.About)
            waitUntil { viewModel.uiState.value.historyLoaded }
            assertEquals(2, viewModel.uiState.value.history.size)
            assertEquals(
                "/admin/api/hive/bees/scout/history",
                harness.server
                    .takeRequest()
                    .url.encodedPath,
            )
            assertFalse(viewModel.uiState.value.historyLoading)
        }

    @Test
    fun loadMoreRunsPagesBeforeOldestRun() =
        runBlocking {
            enqueueInitialDetail()
            val viewModel = BeeDetailViewModel(harness.repository, "scout")
            waitUntil { !viewModel.uiState.value.loading && viewModel.uiState.value.runsLoaded }
            repeat(3) { harness.server.takeRequest() }

            harness.enqueueJson(
                200,
                """
                {"runs":[{"id":490,"automation_id":11,"automation_title":"Release watch","bee_id":"scout",
                "trigger_kind":"schedule","started_at":"2026-12-14T09:00:00Z","outcome":"success",
                "changed":false,"summary":"Quiet","delivered":false,"error":null}],"more":false}
                """.trimIndent(),
            )
            viewModel.loadMoreRuns()
            waitUntil { !viewModel.uiState.value.runsLoadingMore && viewModel.uiState.value.runs.size == 3 }

            assertEquals(
                listOf(501L, 498L, 490L),
                viewModel.uiState.value.runs
                    .map { it.id },
            )
            assertFalse(viewModel.uiState.value.runsMore)
            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/bees/scout/runs", request.url.encodedPath)
            assertEquals("498", request.url.queryParameter("before"))
        }

    @Test
    fun badBeeShowsErrorAndRetryReloads() =
        runBlocking {
            harness.enqueueJson(404, """{"detail":"Bee not found"}""")
            val viewModel = BeeDetailViewModel(harness.repository, "missing")
            waitUntil { !viewModel.uiState.value.loading }

            assertEquals("Not found.", viewModel.uiState.value.error)
            assertNull(viewModel.uiState.value.bee)

            enqueueInitialDetail()
            viewModel.retry()
            waitUntil { !viewModel.uiState.value.loading && viewModel.uiState.value.runsLoaded }

            assertNull(viewModel.uiState.value.error)
            assertEquals(
                "Scout",
                viewModel.uiState.value.bee
                    ?.name,
            )
        }

    @Test
    fun tabFailureShowsErrorAndTabRetryRecovers() =
        runBlocking {
            harness.enqueueFixture("bee.json")
            harness.enqueueFixture("bee_life.json")
            harness.enqueueJson(500, """{"detail":"Database unavailable"}""")
            val viewModel = BeeDetailViewModel(harness.repository, "scout")
            waitUntil { !viewModel.uiState.value.loading && viewModel.uiState.value.runsLoaded }

            assertEquals("Database unavailable", viewModel.uiState.value.runsError)

            harness.enqueueFixture("bee_runs.json")
            viewModel.retryTab(BeeTab.Runs)
            waitUntil { viewModel.uiState.value.runsError == null && viewModel.uiState.value.runs.size == 2 }

            assertNull(viewModel.uiState.value.runsError)
        }
}
