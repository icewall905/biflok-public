package org.biflok.android.feature.teams

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class TeamsPollingTest {
    private lateinit var harness: TeamsTestHarness

    @Before
    fun setUp() {
        harness = TeamsTestHarness()
        Dispatchers.setMain(UnconfinedTestDispatcher())
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
        harness.close()
    }

    @Test
    fun pollingFetchesRunAndTranscriptUntilTerminalThenStops() {
        harness.enqueueFixture(200, "team_run_queued.json")
        harness.enqueueFixture(200, "team_thread_initial.json")
        harness.enqueueFixture(200, "team.json")
        harness.enqueueFixture(200, "team_run_running.json")
        harness.enqueueFixture(200, "team_thread_running.json")
        harness.enqueueFixture(200, "team_run_done.json")
        harness.enqueueFixture(200, "team_thread.json")

        val ticks = Channel<Unit>(Channel.UNLIMITED)
        val viewModel =
            TeamRunViewModel(
                repository = harness.repository(),
                runId = 77L,
                waitForNextPoll = { ticks.receive() },
            )

        awaitState {
            val state = viewModel.state.value
            state.run?.status == "queued" && state.team != null
        }
        val queuedState = viewModel.state.value
        assertEquals("queued", queuedState.run?.status)
        assertEquals(0, queuedState.posts.size)
        assertEquals(88L, queuedState.threadId)
        assertEquals("Research debate", queuedState.team?.name)
        takeAndAssert("GET", "/admin/api/hive/team-runs/77")
        takeAndAssert("GET", "/admin/api/hive/board/threads/88")
        takeAndAssert("GET", "/admin/api/hive/teams/research-debate")

        ticks.trySend(Unit)
        awaitState {
            val state = viewModel.state.value
            state.run?.status == "running" && state.posts.size == 1
        }
        val runningState = viewModel.state.value
        assertEquals(1, runningState.run?.round)
        val runningPost = runningState.posts.single()
        assertEquals("Scout", runningPost.author.name)
        takeAndAssert("GET", "/admin/api/hive/team-runs/77")
        takeAndAssert("GET", "/admin/api/hive/board/threads/88")

        ticks.trySend(Unit)
        awaitState {
            val state = viewModel.state.value
            state.run?.status == "done" && state.posts.size == 2
        }
        val doneState = viewModel.state.value
        val done = doneState.run
        assertNotNull(done)
        assertTrue(done?.displayAnswer?.contains("Replace it now") == true)
        assertEquals("Verifier notes that waiting could find a sale.", done?.displayDissent)
        val postIds = doneState.posts.map { it.id }
        assertEquals(listOf(501L, 502L), postIds)
        takeAndAssert("GET", "/admin/api/hive/team-runs/77")
        takeAndAssert("GET", "/admin/api/hive/board/threads/88")

        ticks.trySend(Unit)
        Thread.sleep(300)
        assertNull(harness.takeRequestOrNull())
    }

    private fun takeAndAssert(
        method: String,
        path: String,
    ) {
        val request = harness.takeRequest()
        assertEquals(method, request.method)
        assertEquals(path, request.url.encodedPath)
    }

    private fun awaitState(
        timeoutMillis: Long = 5_000L,
        condition: () -> Boolean,
    ) {
        val deadline = System.currentTimeMillis() + timeoutMillis
        while (System.currentTimeMillis() < deadline) {
            if (condition()) return
            Thread.sleep(10)
        }
        throw AssertionError("Timed out waiting for TeamRunViewModel state")
    }
}
