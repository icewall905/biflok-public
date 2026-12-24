package org.biflok.android.feature.hive

import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test

class RunDetailViewModelTest {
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
    fun loadsRunDetailAndRetriesAfterFailure() =
        runBlocking {
            harness.enqueueJson(500, """{"detail":"Database unavailable"}""")
            val viewModel = RunDetailViewModel(harness.repository, 501L)
            waitUntil { !viewModel.uiState.value.loading }

            assertEquals("Database unavailable", viewModel.uiState.value.error)
            assertNull(viewModel.uiState.value.run)

            harness.enqueueFixture("run_detail.json")
            viewModel.retry()
            waitUntil { !viewModel.uiState.value.loading && viewModel.uiState.value.run != null }

            val run = checkNotNull(viewModel.uiState.value.run)
            assertEquals("success", run.outcome)
            assertEquals(2, run.toolCalls)
            assertEquals(3, run.steps.size)
            assertNull(viewModel.uiState.value.error)
            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/runs/501", request.url.encodedPath)
            // second request
            assertEquals(
                "/admin/api/hive/runs/501",
                harness.server
                    .takeRequest()
                    .url.encodedPath,
            )
        }
}
