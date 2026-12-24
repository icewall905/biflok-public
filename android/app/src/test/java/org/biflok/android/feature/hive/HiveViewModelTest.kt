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

class HiveViewModelTest {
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

    @Test
    fun adminLoadsLiveEndpointAndExposesCounts() =
        runBlocking {
            harness.enqueueFixture("live_admin.json")

            val viewModel = HiveViewModel(harness.repository, isAdmin = true, currentUsername = "hugo")
            waitUntil { !viewModel.uiState.value.loading }

            val state = viewModel.uiState.value
            assertNull(state.error)
            assertEquals(3, state.bees.size)
            assertEquals(4, state.counts.runsToday)
            assertFalse(state.paused)
            assertTrue(state.isAdmin)
            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/live", request.url.encodedPath)
        }

    @Test
    fun nonAdminLoadsBeesAndCannotPause() =
        runBlocking {
            harness.enqueueFixture("bees_non_admin.json")

            val viewModel = HiveViewModel(harness.repository, isAdmin = false, currentUsername = "hugo")
            waitUntil { !viewModel.uiState.value.loading }
            assertEquals(2, viewModel.uiState.value.bees.size)
            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/bees", request.url.encodedPath)

            viewModel.pauseAll(true)
            delay(200L)

            assertEquals(1, harness.server.requestCount)
            assertFalse(viewModel.uiState.value.pausing)
            assertFalse(viewModel.uiState.value.paused)
        }

    @Test
    fun filtersAllWorkingPetsAndMine() =
        runBlocking {
            harness.enqueueFixture("live_admin.json")
            val admin = HiveViewModel(harness.repository, isAdmin = true, currentUsername = "hugo")
            waitUntil { !admin.uiState.value.loading }

            admin.selectFilter(HiveFilter.Working)
            assertEquals(
                listOf("scout"),
                admin.uiState.value.visibleBees
                    .map { it.id },
            )
            admin.selectFilter(HiveFilter.Pets)
            assertEquals(
                listOf("pip"),
                admin.uiState.value.visibleBees
                    .map { it.id },
            )
            admin.selectFilter(HiveFilter.All)
            assertEquals(3, admin.uiState.value.visibleBees.size)

            harness.enqueueFixture("bees_non_admin.json")
            val person = HiveViewModel(harness.repository, isAdmin = false, currentUsername = "hugo")
            waitUntil { !person.uiState.value.loading }
            person.selectFilter(HiveFilter.Mine)
            assertEquals(
                listOf("scout"),
                person.uiState.value.visibleBees
                    .map { it.id },
            )
            person.selectFilter(HiveFilter.All)
            assertEquals(2, person.uiState.value.visibleBees.size)
        }

    @Test
    fun pauseAllSendsRequestThenRefreshesHive() =
        runBlocking {
            harness.enqueueFixture("live_admin.json")
            val viewModel = HiveViewModel(harness.repository, isAdmin = true)
            waitUntil { !viewModel.uiState.value.loading }
            harness.server.takeRequest()

            harness.enqueueFixture("pause_response.json")
            harness.enqueueJson(200, hiveFixture("live_admin.json").replace("\"paused\": false", "\"paused\": true"))
            viewModel.pauseAll(true)
            waitUntil { !viewModel.uiState.value.pausing && viewModel.uiState.value.paused }

            val put = harness.server.takeRequest()
            assertEquals("PUT", put.method)
            assertEquals("/admin/api/hive/pause", put.url.encodedPath)
            assertTrue(checkNotNull(put.body).utf8().contains("\"paused\":true"))
            val refresh = harness.server.takeRequest()
            assertEquals("/admin/api/hive/live", refresh.url.encodedPath)
            assertTrue(viewModel.uiState.value.paused)
            assertNull(viewModel.uiState.value.pauseError)
        }

    @Test
    fun pauseFailureShowsErrorAndKeepsState() =
        runBlocking {
            harness.enqueueFixture("live_admin.json")
            val viewModel = HiveViewModel(harness.repository, isAdmin = true)
            waitUntil { !viewModel.uiState.value.loading }
            harness.server.takeRequest()

            harness.enqueueJson(403, """{"detail":"Administrator access required"}""")
            viewModel.pauseAll(true)
            waitUntil { !viewModel.uiState.value.pausing && viewModel.uiState.value.pauseError != null }

            assertEquals("Administrator access required", viewModel.uiState.value.pauseError)
            assertFalse(viewModel.uiState.value.paused)
        }

    @Test
    fun errorStateAndRetry() =
        runBlocking {
            harness.enqueueJson(500, """{"detail":"Database unavailable"}""")
            val viewModel = HiveViewModel(harness.repository, isAdmin = true)
            waitUntil { !viewModel.uiState.value.loading }

            assertEquals("Database unavailable", viewModel.uiState.value.error)
            assertTrue(
                viewModel.uiState.value.bees
                    .isEmpty(),
            )

            harness.enqueueFixture("live_admin.json")
            viewModel.retry()
            waitUntil {
                viewModel.uiState.value.bees
                    .isNotEmpty()
            }

            assertNull(viewModel.uiState.value.error)
            assertEquals(3, viewModel.uiState.value.bees.size)
        }

    @Test
    fun refreshFailureKeepsLastSnapshotAndMarksStale() =
        runBlocking {
            harness.enqueueFixture("live_admin.json")
            val viewModel = HiveViewModel(harness.repository, isAdmin = true)
            waitUntil { !viewModel.uiState.value.loading }
            harness.server.takeRequest()

            harness.enqueueJson(503, """{"detail":"Temporarily unavailable"}""")
            viewModel.refresh()
            waitUntil { !viewModel.uiState.value.refreshing && viewModel.uiState.value.stale }

            assertEquals(3, viewModel.uiState.value.bees.size)
            assertTrue(viewModel.uiState.value.stale)
            assertNull(viewModel.uiState.value.error)
        }
}
