package org.biflok.android.feature.research

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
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
class ResearchViewModelsTest {
    private class FakeResearchRepository(
        override var isAdmin: Boolean = true,
    ) : ResearchDataSource {
        override val endpointFamily: ResearchEndpointFamily = researchEndpointFamily(isAdmin)
        var listResult: Outcome<ResearchListResponseDto> = Outcome.Ok(ResearchFixtures.list())
        var listResults = ArrayDeque<Outcome<ResearchListResponseDto>>()
        var reportResult: Outcome<ResearchReportResponseDto> = Outcome.Ok(ResearchFixtures.report())
        var startResult: Outcome<ResearchStartResponseDto> = Outcome.Ok(ResearchFixtures.start())
        var cancelResult: Outcome<ResearchCancelResponseDto> = Outcome.Ok(ResearchFixtures.cancel())
        var deleteResult: Outcome<ResearchDeleteResponseDto> = Outcome.Ok(ResearchFixtures.delete())

        var listCalls = 0
        var reportCalls = 0
        var startCalls = 0
        var cancelCalls = 0
        var deleteCalls = 0
        var lastBefore: Int? = null
        var lastReportId: Int? = null
        var lastStart: Pair<String, String>? = null
        var lastCancelId: Int? = null
        var lastDeleteId: Int? = null

        override suspend fun listReports(before: Int?): Outcome<ResearchListResponseDto> {
            listCalls += 1
            lastBefore = before
            return listResults.removeFirstOrNull() ?: listResult
        }

        override suspend fun getReport(id: Int): Outcome<ResearchReportResponseDto> {
            reportCalls += 1
            lastReportId = id
            return reportResult
        }

        override suspend fun startReport(
            question: String,
            depth: String,
        ): Outcome<ResearchStartResponseDto> {
            startCalls += 1
            lastStart = question to depth
            return startResult
        }

        override suspend fun cancelReport(id: Int): Outcome<ResearchCancelResponseDto> {
            cancelCalls += 1
            lastCancelId = id
            return cancelResult
        }

        override suspend fun deleteReport(id: Int): Outcome<ResearchDeleteResponseDto> {
            deleteCalls += 1
            lastDeleteId = id
            return deleteResult
        }
    }

    private class FakeEvents : ResearchEventSource {
        var lastReportId: Int? = null
        var lastCalled = false

        override fun debouncedRefresh(reportId: Int?): Flow<ResearchEvent> {
            lastCalled = true
            lastReportId = reportId
            return emptyFlow()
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
    fun listViewModelLoadsRefreshesPagedReportsAndCarriesRole() {
        val repo = FakeResearchRepository(isAdmin = false)
        val events = FakeEvents()
        val vm = ResearchListViewModel(repo, events)

        val initial = vm.state.value
        assertFalse(initial.loading)
        assertNull(initial.error)
        assertEquals(listOf(45, 42), initial.reports.map { it.id })
        assertTrue(initial.more)
        assertEquals(1, repo.listCalls)
        assertNull(repo.lastBefore)
        assertFalse(vm.isAdmin)
        assertEquals(ResearchEndpointFamily.HiveResearch, vm.endpointFamily)

        vm.refreshEvents()
        assertTrue(events.lastCalled)
        assertNull(events.lastReportId)
        vm.onLiveEvent()
        assertEquals(2, repo.listCalls)

        repo.listResults.add(
            Outcome.Ok(
                ResearchListResponseDto(
                    reports = listOf(ResearchSummaryDto(id = 42), ResearchSummaryDto(id = 30)),
                    more = false,
                ),
            ),
        )
        vm.loadMore()
        assertEquals(42, repo.lastBefore)
        val paged = vm.state.value
        assertEquals(listOf(45, 42, 30), paged.reports.map { it.id })
        assertFalse(paged.more)
        assertFalse(paged.loadingMore)

        val callsBefore = repo.listCalls
        vm.loadMore()
        assertEquals(callsBefore, repo.listCalls)
    }

    @Test
    fun listViewModelMapsLoadErrorsAndRetries() {
        val repo = FakeResearchRepository()
        repo.listResult = Outcome.Err(ApiError.Offline)
        val vm = ResearchListViewModel(repo)
        assertFalse(vm.state.value.loading)
        assertEquals(ApiError.UNREACHABLE_MESSAGE, vm.state.value.error)

        repo.listResult = Outcome.Ok(ResearchFixtures.list())
        vm.retry()
        assertNull(vm.state.value.error)
        assertEquals(2, vm.state.value.reports.size)

        repo.listResult = Outcome.Err(ApiError.Forbidden("Not your reports"))
        vm.refresh()
        assertEquals("Not your reports", vm.state.value.error)
        assertFalse(vm.state.value.refreshing)

        repo.listResult = Outcome.Err(ApiError.Offline)
        vm.onLiveEvent()
        assertEquals(ApiError.UNREACHABLE_MESSAGE, vm.state.value.error)
    }

    @Test
    fun listViewModelCreatesReportValidatesQuestionAndMapsErrors() {
        val repo = FakeResearchRepository()
        val vm = ResearchListViewModel(repo)
        var createdId: Int? = null

        vm.createReport("Hi", "normal") { createdId = it }
        assertEquals(0, repo.startCalls)
        assertNull(createdId)
        assertEquals("Ask a full question.", vm.state.value.actionError)

        vm.createReport("  Why is the sky blue?  ", "deep") { createdId = it }
        assertEquals(1, repo.startCalls)
        assertEquals("Why is the sky blue?" to "deep", repo.lastStart)
        assertEquals(46, createdId)
        assertFalse(vm.state.value.creating)
        assertNull(vm.state.value.actionError)

        createdId = null
        repo.startResult = Outcome.Err(ApiError.Conflict("You already have four unfinished research requests", null))
        vm.createReport("Another full question", "quick") { createdId = it }
        assertNull(createdId)
        assertEquals("You already have four unfinished research requests", vm.state.value.actionError)
        assertFalse(vm.state.value.creating)
        vm.dismissActionError()
        assertNull(vm.state.value.actionError)
    }

    @Test
    fun reportViewModelLoadsSortedSourcesRefreshesOnMatchingEventsAndHandlesDelete() {
        val repo = FakeResearchRepository()
        val events = FakeEvents()
        val vm = ResearchReportViewModel(repo, reportId = 42, events = events)
        val initial = vm.state.value
        assertFalse(initial.loading)
        assertEquals(42, initial.report?.id)
        assertEquals(listOf(1, 2), initial.sources.map { it.n })
        assertEquals(1, repo.reportCalls)
        assertEquals(42, repo.lastReportId)

        vm.refreshEvents()
        assertTrue(events.lastCalled)
        assertEquals(42, events.lastReportId)
        vm.onLiveEvent(ResearchEvent.Status(99))
        assertEquals(1, repo.reportCalls)
        vm.onLiveEvent(ResearchEvent.Status(42))
        assertEquals(2, repo.reportCalls)
        vm.onLiveEvent(ResearchEvent.Reset)
        assertEquals(3, repo.reportCalls)

        var deleted = false
        vm.deleteReport { deleted = true }
        assertTrue(deleted)
        assertTrue(repo.lastDeleteId == 42)
        assertFalse(vm.state.value.acting)
        assertNull(vm.state.value.actionError)
    }

    @Test
    fun reportViewModelCancelsUpdatesStatusAndMapsErrors() {
        val repo = FakeResearchRepository()
        repo.reportResult =
            Outcome.Ok(
                ResearchReportResponseDto(
                    report = ResearchReportDto(id = 42, question = "running", status = "gathering"),
                    sources = emptyList(),
                ),
            )
        val vm = ResearchReportViewModel(repo, reportId = 42)
        val initial = vm.state.value
        assertEquals("gathering", initial.report?.status)

        vm.cancelReport()
        assertEquals(42, repo.lastCancelId)
        assertEquals(1, repo.cancelCalls)
        val cancelled = vm.state.value
        assertEquals("cancelled", cancelled.report?.status)
        assertFalse(cancelled.acting)
        assertNull(cancelled.actionError)
        assertEquals(1, repo.reportCalls)

        repo.cancelResult = Outcome.Err(ApiError.Forbidden("You cannot cancel this research report"))
        vm.cancelReport()
        assertEquals("You cannot cancel this research report", vm.state.value.actionError)
        assertFalse(vm.state.value.acting)

        var deleted = false
        repo.deleteResult = Outcome.Err(ApiError.Conflict("Cannot delete now", null))
        vm.deleteReport { deleted = true }
        assertFalse(deleted)
        assertEquals("Cannot delete now", vm.state.value.actionError)
        assertEquals(1, repo.deleteCalls)
    }

    @Test
    fun reportViewModelCancelRaceReloadsWhenServerReturnsNonCancelledStatus() {
        val repo = FakeResearchRepository()
        repo.reportResult =
            Outcome.Ok(
                ResearchReportResponseDto(
                    report = ResearchReportDto(id = 42, question = "running", status = "gathering"),
                    sources = emptyList(),
                ),
            )
        val vm = ResearchReportViewModel(repo, reportId = 42)
        val initialReport = vm.state.value.report
        assertEquals("gathering", initialReport?.status)
        assertNull(initialReport?.body)

        repo.cancelResult = Outcome.Ok(ResearchCancelResponseDto(status = "done"))
        repo.reportResult = Outcome.Ok(ResearchFixtures.report())
        vm.cancelReport()

        assertEquals(2, repo.reportCalls)
        val state = vm.state.value
        val report = state.report
        assertEquals("done", report?.status)
        assertTrue((report?.body ?: "").contains("Heat pumps work well"))
        assertEquals(2, state.sources.size)
        assertFalse(state.acting)
        assertNull(state.actionError)
        assertFalse(state.refreshing)
    }

    @Test
    fun reportViewModelMapsLoadErrorAndRetries() {
        val repo = FakeResearchRepository()
        repo.reportResult = Outcome.Err(ApiError.NotFound)
        val vm = ResearchReportViewModel(repo, reportId = 42)
        assertFalse(vm.state.value.loading)
        assertNull(vm.state.value.report)
        assertEquals("Not found.", vm.state.value.error)

        repo.reportResult = Outcome.Ok(ResearchFixtures.report())
        vm.retry()
        val loaded = vm.state.value
        assertEquals(42, loaded.report?.id)
        assertNull(loaded.error)
        assertFalse(loaded.loading)
    }
}
