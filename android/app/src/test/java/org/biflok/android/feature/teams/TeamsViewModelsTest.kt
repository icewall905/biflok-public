package org.biflok.android.feature.teams

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class TeamsViewModelsTest {
    private class FakeTeamsRepository : TeamsDataSource {
        override val serverOrigin: String = "https://biflok.example"

        val sampleTeam =
            TeamDto(
                id = "research-debate",
                name = "Research debate",
                protocol = "debate",
                rounds = 2,
                members =
                    listOf(
                        TeamMemberDto(beeId = "scout", role = "side_a", name = "Scout"),
                        TeamMemberDto(beeId = "verifier", role = "judge", name = "Verifier"),
                    ),
                rev = 2,
                seeded = true,
            )
        val queuedRun =
            TeamRunDto(
                id = 77L,
                teamId = "research-debate",
                question = "Should we replace the dishwasher now or wait until spring?",
                status = "queued",
                round = 0,
                threadId = 88L,
                createdAt = "2026-12-16T17:00:00Z",
            )
        val runningRun =
            queuedRun.copy(
                status = "running",
                round = 1,
                stats = mapOf("model_calls" to kotlinx.serialization.json.JsonPrimitive(1)),
            )
        val doneRun =
            queuedRun.copy(
                status = "done",
                round = 2,
                answer = "**Replace it now.**",
                dissent = "Verifier notes that waiting could find a sale.",
                finishedAt = "2026-12-16T17:01:10Z",
            )
        val initialThread = TeamThreadDto(posts = emptyList())
        val runningThread =
            TeamThreadDto(
                posts =
                    listOf(
                        TeamPostDto(
                            id = 501L,
                            author = TeamPostAuthorDto(kind = "bee", ref = "scout", name = "Scout"),
                            body = "Side A: replacing now avoids another repair.",
                            createdAt = "2026-12-16T17:00:20Z",
                        ),
                    ),
            )
        val doneThread =
            TeamThreadDto(
                posts =
                    runningThread.posts +
                        TeamPostDto(
                            id = 502L,
                            author = TeamPostAuthorDto(kind = "bee", ref = "verifier", name = "Verifier"),
                            body = "Judge: replace now.",
                            createdAt = "2026-12-16T17:01:05Z",
                        ),
            )

        var teamsResult: Outcome<TeamsResponse> = Outcome.Ok(TeamsResponse(listOf(sampleTeam)))
        var teamResult: Outcome<TeamDto> = Outcome.Ok(sampleTeam)
        var historyResult: Outcome<TeamHistoryResponse> =
            Outcome.Ok(
                TeamHistoryResponse(
                    listOf(TeamRevisionDto(rev = 1, op = "seed", reason = "Seeded")),
                ),
            )
        var startResult: Outcome<TeamStartResponse> = Outcome.Ok(TeamStartResponse(77L, 88L))
        var defaultRunResult: Outcome<TeamRunResponse> = Outcome.Ok(TeamRunResponse(queuedRun, 88L))
        var defaultThreadResult: Outcome<TeamThreadDto> = Outcome.Ok(initialThread)
        var cancelResult: Outcome<TeamCancelResponse> = Outcome.Ok(TeamCancelResponse("cancelled"))

        val runQueue = ArrayDeque<Outcome<TeamRunResponse>>()
        val threadQueue = ArrayDeque<Outcome<TeamThreadDto>>()

        var teamsCalls = 0
        var teamCalls = 0
        var historyCalls = 0
        var startCalls = 0
        var runCalls = 0
        var threadCalls = 0
        var cancelCalls = 0
        var lastStartId: String? = null
        var lastStartQuestion: String? = null
        var lastThreadId: Long? = null

        override suspend fun teams(): Outcome<TeamsResponse> {
            teamsCalls += 1
            return teamsResult
        }

        override suspend fun team(id: String): Outcome<TeamDto> {
            teamCalls += 1
            return teamResult
        }

        override suspend fun history(id: String): Outcome<TeamHistoryResponse> {
            historyCalls += 1
            return historyResult
        }

        override suspend fun start(
            id: String,
            question: String,
        ): Outcome<TeamStartResponse> {
            startCalls += 1
            lastStartId = id
            lastStartQuestion = question
            return startResult
        }

        override suspend fun run(id: Long): Outcome<TeamRunResponse> {
            runCalls += 1
            return runQueue.removeFirstOrNull() ?: defaultRunResult
        }

        override suspend fun cancel(id: Long): Outcome<TeamCancelResponse> {
            cancelCalls += 1
            return cancelResult
        }

        override suspend fun thread(id: Long): Outcome<TeamThreadDto> {
            threadCalls += 1
            lastThreadId = id
            return threadQueue.removeFirstOrNull() ?: defaultThreadResult
        }
    }

    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    @Test
    fun teamsViewModelLoadsRefreshesAndMapsErrors() {
        val repo = FakeTeamsRepository()
        val vm = TeamsViewModel(repo)

        val loaded = vm.state.value
        assertFalse(loaded.loading)
        val teamIds = loaded.teams.map { it.id }
        assertEquals(listOf("research-debate"), teamIds)
        assertEquals(1, repo.teamsCalls)
        assertEquals("https://biflok.example", vm.serverOrigin)

        vm.refresh()
        assertEquals(2, repo.teamsCalls)
        assertFalse(vm.state.value.refreshing)

        repo.teamsResult = Outcome.Err(ApiError.Offline)
        vm.refresh()
        assertEquals(ApiError.UNREACHABLE_MESSAGE, vm.state.value.error)
        assertFalse(vm.state.value.refreshing)

        repo.teamsResult = Outcome.Err(ApiError.Forbidden("Admins only"))
        vm.retry()
        assertEquals("Admins only", vm.state.value.error)
    }

    @Test
    fun teamDetailLoadsTeamAndHistoryAndStartsOnlyWhenCalled() {
        val repo = FakeTeamsRepository()
        val vm = TeamDetailViewModel("research-debate", repo)

        assertFalse(vm.state.value.loading)
        val loaded = vm.state.value
        assertEquals("Research debate", loaded.team?.name)
        assertEquals(1, loaded.history.size)
        assertEquals(1, repo.teamCalls)
        assertEquals(1, repo.historyCalls)
        assertNull(vm.state.value.startedRunId)
        assertEquals(0, repo.startCalls)

        vm.startTeam("   ")
        assertEquals(0, repo.startCalls)
        assertEquals("Ask the team a question.", vm.state.value.actionError)

        vm.startTeam("x".repeat(MAX_TEAM_QUESTION + 1))
        assertEquals(0, repo.startCalls)
        assertEquals("A question can be at most $MAX_TEAM_QUESTION characters.", vm.state.value.actionError)

        vm.startTeam("  Should we buy it?  ")
        assertEquals(1, repo.startCalls)
        assertEquals("research-debate", repo.lastStartId)
        assertEquals("Should we buy it?", repo.lastStartQuestion)
        assertEquals(77L, vm.state.value.startedRunId)
        assertFalse(vm.state.value.starting)
        assertNull(vm.state.value.actionError)

        vm.consumeStartedRun()
        assertNull(vm.state.value.startedRunId)

        repo.startResult = Outcome.Err(ApiError.Validation("Invalid request"))
        vm.startTeam("Can this start?")
        assertEquals("Invalid request", vm.state.value.actionError)
        assertNull(vm.state.value.startedRunId)
        assertEquals(2, repo.startCalls)

        repo.startResult = Outcome.Ok(TeamStartResponse(78L, 89L))
        vm.retryAction()
        assertEquals(3, repo.startCalls)
        assertEquals("Can this start?", repo.lastStartQuestion)
        assertEquals(78L, vm.state.value.startedRunId)
    }

    @Test
    fun teamDetailMapsTeamAndHistoryErrors() {
        val repo = FakeTeamsRepository()
        repo.teamResult = Outcome.Err(ApiError.NotFound)
        val missingVm = TeamDetailViewModel("missing", repo)
        assertEquals("Not found.", missingVm.state.value.error)
        assertNull(missingVm.state.value.team)
        assertFalse(missingVm.state.value.loading)

        repo.teamResult = Outcome.Ok(repo.sampleTeam)
        repo.historyResult = Outcome.Err(ApiError.Server("History unavailable"))
        val historyVm = TeamDetailViewModel("research-debate", repo)
        assertNull(historyVm.state.value.error)
        assertEquals("History unavailable", historyVm.state.value.historyError)
        val history = historyVm.state.value.history
        assertTrue(history.isEmpty())
    }

    @Test
    fun teamRunPollsEveryTwoSecondsUntilTerminalAndStops() =
        runTest {
            Dispatchers.setMain(StandardTestDispatcher(testScheduler))
            val repo = FakeTeamsRepository()
            repo.runQueue.addAll(
                listOf(
                    Outcome.Ok(TeamRunResponse(repo.queuedRun, 88L)),
                    Outcome.Ok(TeamRunResponse(repo.runningRun, 88L)),
                    Outcome.Ok(TeamRunResponse(repo.doneRun, 88L)),
                ),
            )
            repo.threadQueue.addAll(
                listOf(
                    Outcome.Ok(repo.initialThread),
                    Outcome.Ok(repo.runningThread),
                    Outcome.Ok(repo.doneThread),
                ),
            )
            val vm = TeamRunViewModel(repo, 77L)

            runCurrent()
            assertEquals(1, repo.runCalls)
            assertEquals(1, repo.threadCalls)
            assertEquals(88L, repo.lastThreadId)
            val queuedState = vm.state.value
            assertEquals("queued", queuedState.run?.status)
            assertTrue(queuedState.posts.isEmpty())
            assertEquals(1, repo.teamCalls)

            vm.onScreenEntered()
            vm.onScreenEntered()
            advanceTimeBy(1_999L)
            runCurrent()
            assertEquals(1, repo.runCalls)
            assertEquals(1, repo.threadCalls)

            advanceTimeBy(1L)
            runCurrent()
            assertEquals(2, repo.runCalls)
            assertEquals(2, repo.threadCalls)
            val runningState = vm.state.value
            assertEquals("running", runningState.run?.status)
            assertEquals(1, runningState.run?.round)
            val runningPostIds = runningState.posts.map { it.id }
            assertEquals(listOf(501L), runningPostIds)

            advanceTimeBy(TEAM_POLL_INTERVAL_MILLIS)
            runCurrent()
            assertEquals(3, repo.runCalls)
            assertEquals(3, repo.threadCalls)
            val doneState = vm.state.value
            assertEquals("done", doneState.run?.status)
            assertEquals("**Replace it now.**", doneState.run?.answer)
            assertEquals(
                "Verifier notes that waiting could find a sale.",
                doneState.run?.dissent,
            )
            val donePostIds = doneState.posts.map { it.id }
            assertEquals(listOf(501L, 502L), donePostIds)

            advanceTimeBy(TEAM_POLL_INTERVAL_MILLIS * 5)
            runCurrent()
            assertEquals(3, repo.runCalls)
            assertEquals(3, repo.threadCalls)
            vm.onScreenLeft()
        }

    @Test
    fun teamRunStopsPollingWhenScreenLeavesAndResumesOnceWhenEntered() =
        runTest {
            Dispatchers.setMain(StandardTestDispatcher(testScheduler))
            val repo = FakeTeamsRepository()
            repo.defaultRunResult = Outcome.Ok(TeamRunResponse(repo.runningRun, 88L))
            repo.defaultThreadResult = Outcome.Ok(repo.runningThread)
            val vm = TeamRunViewModel(repo, 77L)

            runCurrent()
            assertEquals(1, repo.runCalls)
            vm.onScreenLeft()
            advanceTimeBy(TEAM_POLL_INTERVAL_MILLIS * 10)
            runCurrent()
            assertEquals(1, repo.runCalls)
            assertEquals(1, repo.threadCalls)

            vm.onScreenEntered()
            vm.onScreenEntered()
            advanceTimeBy(TEAM_POLL_INTERVAL_MILLIS)
            runCurrent()
            assertEquals(2, repo.runCalls)
            assertEquals(2, repo.threadCalls)
            advanceTimeBy(TEAM_POLL_INTERVAL_MILLIS)
            runCurrent()
            assertEquals(3, repo.runCalls)
            assertEquals(3, repo.threadCalls)
            vm.onScreenLeft()
        }

    @Test
    fun teamRunCancelSendsRequestAndStopsPolling() =
        runTest {
            Dispatchers.setMain(StandardTestDispatcher(testScheduler))
            val repo = FakeTeamsRepository()
            val vm = TeamRunViewModel(repo, 77L)
            runCurrent()
            val queuedState = vm.state.value
            assertEquals("queued", queuedState.run?.status)
            assertEquals(0, repo.cancelCalls)
            assertEquals(1, repo.runCalls)

            vm.cancelRun()
            runCurrent()
            assertEquals(1, repo.cancelCalls)
            val cancelledState = vm.state.value
            assertEquals("cancelled", cancelledState.run?.status)
            assertFalse(cancelledState.cancelling)
            assertNull(vm.state.value.actionError)

            advanceTimeBy(TEAM_POLL_INTERVAL_MILLIS * 5)
            runCurrent()
            assertEquals(1, repo.runCalls)
            assertEquals(1, repo.threadCalls)

            vm.cancelRun()
            assertEquals(1, repo.cancelCalls)
            vm.onScreenLeft()
        }

    @Test
    fun teamRunCancelErrorShowsRetryAndDoesNotCancelTerminalRun() =
        runTest {
            Dispatchers.setMain(StandardTestDispatcher(testScheduler))
            val repo = FakeTeamsRepository()
            repo.defaultRunResult = Outcome.Ok(TeamRunResponse(repo.runningRun, 88L))
            repo.cancelResult = Outcome.Err(ApiError.Conflict("Someone changed this", detail = null))
            val vm = TeamRunViewModel(repo, 77L)
            runCurrent()

            vm.cancelRun()
            runCurrent()
            assertEquals(1, repo.cancelCalls)
            assertEquals("Someone changed this", vm.state.value.actionError)
            assertFalse(vm.state.value.cancelling)

            vm.retryAction()
            runCurrent()
            assertEquals(2, repo.cancelCalls)

            val terminalRepo = FakeTeamsRepository()
            terminalRepo.defaultRunResult = Outcome.Ok(TeamRunResponse(repo.doneRun, 88L))
            val terminalVm = TeamRunViewModel(terminalRepo, 77L)
            runCurrent()
            terminalVm.cancelRun()
            assertEquals(0, terminalRepo.cancelCalls)
            vm.onScreenLeft()
            terminalVm.onScreenLeft()
        }

    @Test
    fun teamRunInitialErrorAndPollErrorMapWithRetry() =
        runTest {
            Dispatchers.setMain(StandardTestDispatcher(testScheduler))
            val repo = FakeTeamsRepository()
            repo.runQueue.add(Outcome.Err(ApiError.Offline))
            val vm = TeamRunViewModel(repo, 77L)
            runCurrent()
            assertEquals(ApiError.UNREACHABLE_MESSAGE, vm.state.value.error)
            assertFalse(vm.state.value.loading)
            assertNull(vm.state.value.run)

            repo.runQueue.add(Outcome.Ok(TeamRunResponse(repo.queuedRun, 88L)))
            repo.threadQueue.add(Outcome.Ok(repo.initialThread))
            vm.retry()
            runCurrent()
            assertNull(vm.state.value.error)
            val queuedState = vm.state.value
            assertEquals("queued", queuedState.run?.status)
            assertEquals(2, repo.runCalls)
            assertEquals(1, repo.threadCalls)

            repo.runQueue.add(Outcome.Err(ApiError.Forbidden("You cannot read this team run")))
            advanceTimeBy(TEAM_POLL_INTERVAL_MILLIS)
            runCurrent()
            assertEquals("You cannot read this team run", vm.state.value.actionError)
            val polledState = vm.state.value
            assertEquals("queued", polledState.run?.status)

            repo.runQueue.add(Outcome.Ok(TeamRunResponse(repo.doneRun, 88L)))
            repo.threadQueue.add(Outcome.Ok(repo.doneThread))
            vm.retryAction()
            advanceUntilIdle()
            val doneState = vm.state.value
            assertEquals("done", doneState.run?.status)
            assertEquals(4, repo.runCalls)
            vm.onScreenLeft()
        }
}
