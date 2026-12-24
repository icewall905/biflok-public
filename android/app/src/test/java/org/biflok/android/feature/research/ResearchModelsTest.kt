package org.biflok.android.feature.research

import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.firstOrNull
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeoutOrNull
import org.biflok.android.core.ui.StatePillTone
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class ResearchModelsTest {
    @Test
    fun depthOptionsAndStatusHelpersMatchConsole() {
        assertEquals(listOf("quick", "normal", "deep"), RESEARCH_DEPTHS.map { it.id })
        assertEquals(listOf("Quick", "Normal", "Deep"), RESEARCH_DEPTHS.map { it.label })
        assertEquals("A few sources, a minute or two.", RESEARCH_DEPTHS.first().hint)
        assertEquals("A solid answer with a handful of good sources.", RESEARCH_DEPTHS[1].hint)
        assertEquals("Many sources, checked carefully. Takes longer.", RESEARCH_DEPTHS.last().hint)
        assertEquals("normal", DEFAULT_RESEARCH_DEPTH)

        assertEquals(
            setOf("queued", "planning", "gathering", "writing", "verifying"),
            RUNNING_RESEARCH_STATUSES,
        )
        assertTrue(isRunningResearchStatus("gathering"))
        assertFalse(isRunningResearchStatus("done"))

        assertEquals("Waiting to start", researchStatusText("queued"))
        assertEquals("Planning the questions", researchStatusText("planning"))
        assertEquals("Reading sources", researchStatusText("gathering"))
        assertEquals("Writing the report", researchStatusText("writing"))
        assertEquals("Checking every citation", researchStatusText("verifying"))
        assertEquals("Done", researchStatusText("done"))
        assertEquals("Partly done: it ran out of time or budget", researchStatusText("partial"))
        assertEquals("Failed", researchStatusText("failed"))
        assertEquals("Cancelled", researchStatusText("cancelled"))
        assertEquals("unknown", researchStatusText("unknown"))

        assertEquals(0, researchStepIndex("queued"))
        assertEquals(0, researchStepIndex("planning"))
        assertEquals(1, researchStepIndex("gathering"))
        assertEquals(2, researchStepIndex("writing"))
        assertEquals(3, researchStepIndex("verifying"))
        assertEquals(4, researchStepIndex("done"))
        assertEquals(4, researchStepIndex("partial"))
        assertEquals(0, researchStepIndex("failed"))

        assertEquals(StatePillTone.Working, researchStatusTone("queued"))
        assertEquals(StatePillTone.Info, researchStatusTone("done"))
        assertEquals(StatePillTone.Waiting, researchStatusTone("partial"))
        assertEquals(StatePillTone.Failed, researchStatusTone("failed"))
        assertEquals(StatePillTone.Idle, researchStatusTone("cancelled"))
    }

    @Test
    fun endpointFamilyIsHiveResearchForBothRoles() {
        assertEquals(ResearchEndpointFamily.HiveResearch, researchEndpointFamily(isAdmin = true))
        assertEquals(ResearchEndpointFamily.HiveResearch, researchEndpointFamily(isAdmin = false))
    }

    @Test
    fun onlyHttpAndHttpsWebUrlsAreAllowed() {
        assertTrue(isWebUrl("https://example.com/path?q=1"))
        assertTrue(isWebUrl("http://192.0.2.166:5992/report"))
        assertFalse(isWebUrl(""))
        assertFalse(isWebUrl("   "))
        assertFalse(isWebUrl("example.com"))
        assertFalse(isWebUrl("/relative/path"))
        assertFalse(isWebUrl("javascript:alert(1)"))
        assertFalse(isWebUrl("file:///etc/passwd"))
        assertFalse(isWebUrl("intent://example.com"))
        assertFalse(isWebUrl("data:text/html,hello"))
        assertFalse(isWebUrl("https://user:pass@example.com/secret"))
        assertFalse(isWebUrl("https://example.com/bad path"))

        assertEquals("example.com", researchSourceHost("https://www.example.com/a"))
        assertEquals("example.org", researchSourceHost("https://example.org/a"))
        assertEquals("not a url", researchSourceHost("not a url"))
    }
}

class ResearchEventsTest {
    private lateinit var harness: ResearchTestHarness

    @Before
    fun setUp() {
        harness = ResearchTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun parsesResearchStatusAndResetFrames() {
        assertEquals(
            ResearchEvent.Status(reportId = 42),
            parseResearchEvent(
                "research.status",
                """{"id":"e-1","kind":"research.status","at":"2026-12-16T10:00:00Z","data":{"report_id":42,"status":"gathering"}}""",
            ),
        )
        assertEquals(
            ResearchEvent.Status(reportId = 45),
            parseResearchEvent("research.status", """{"report_id":45}"""),
        )
        assertEquals(ResearchEvent.Status(reportId = null), parseResearchEvent("research.status", """{}"""))
        assertEquals(ResearchEvent.Reset, parseResearchEvent("reset", "{}"))
        assertNull(parseResearchEvent("run.step", "{}"))
        assertNull(parseResearchEvent("research.status", "not json"))
        assertNull(parseResearchEvent(null, "{}"))
    }

    @Test
    fun trailingDebounceCollapsesBurstsAndWaitsForSilence() =
        runTest {
            val events =
                flow {
                    emit(1)
                    kotlinx.coroutines.delay(800)
                    emit(2)
                    kotlinx.coroutines.delay(800)
                    emit(3)
                    kotlinx.coroutines.delay(1_500)
                }.debounceResearchTrailing(1_000)

            val received = events.toList()

            assertEquals(listOf(3), received)
            assertEquals(3_100L, currentTime)
        }

    @Test
    fun sseResearchEventsTriggerDebouncedRefreshForTheReport() =
        runBlocking {
            harness.enqueueSse(
                listOf(
                    sseFrame(
                        "1",
                        "research.status",
                        """{"id":"1","kind":"research.status","data":{"report_id":42,"status":"gathering"}}""",
                    ),
                    sseFrame(
                        "2",
                        "research.status",
                        """{"id":"2","kind":"research.status","data":{"report_id":99,"status":"done"}}""",
                    ),
                ).joinToString(""),
            )
            val events =
                ResearchEvents(
                    apiClient = harness.apiClient(),
                    reconnectDelayMillis = 5_000L,
                    debounceMillis = 50L,
                )

            val received =
                withTimeoutOrNull(1_000L) {
                    events.debouncedRefresh(reportId = 42).firstOrNull()
                }

            assertEquals(ResearchEvent.Status(reportId = 42), received)
            val request = harness.takeRequest()
            assertEquals("/admin/api/hive/events", request.url.encodedPath)
            assertEquals("text/event-stream", request.headers["Accept"])
        }

    @Test
    fun restartAfterStopSendsLastEventIdAndEmitsReset() =
        runBlocking {
            harness.enqueueSse(
                sseFrame(
                    "5",
                    "research.status",
                    """{"id":"5","kind":"research.status","data":{"report_id":42,"status":"gathering"}}""",
                ),
            )
            val events =
                ResearchEvents(
                    apiClient = harness.apiClient(),
                    reconnectDelayMillis = 5_000L,
                    debounceMillis = 80L,
                )

            val first =
                withTimeoutOrNull(1_000L) {
                    events.debouncedRefresh(reportId = 42).first()
                }
            assertEquals(ResearchEvent.Status(reportId = 42), first)
            val firstRequest = harness.takeRequest()
            assertNull(firstRequest.headers["Last-Event-ID"])
            assertEquals("5", events.lastSeenEventId())

            harness.enqueueSse("")
            val restarted =
                withTimeoutOrNull(1_000L) {
                    events.debouncedRefresh(reportId = 42).first()
                }
            assertEquals(ResearchEvent.Reset, restarted)
            val restartedRequest = harness.takeRequest()
            assertEquals("5", restartedRequest.headers["Last-Event-ID"])
        }

    private fun sseFrame(
        id: String,
        event: String,
        data: String,
    ): String = "id: $id\nevent: $event\ndata: $data\n\n"
}

class ResearchReportPollingTest {
    @Test
    fun pollsWhileRunningAndStopsOnTerminalStatus() =
        runTest {
            var status = "gathering"
            var polls = 0
            val pollDispatcher = StandardTestDispatcher(testScheduler)
            val job =
                launch {
                    pollReportWhileRunning(
                        intervalMillis = 1_000L,
                        pollDispatcher = pollDispatcher,
                        currentStatus = { status },
                        onPoll = {
                            polls += 1
                            if (polls == 2) status = "done"
                        },
                    )
                }

            advanceTimeBy(1_000L)
            runCurrent()
            assertEquals(1, polls)
            assertFalse(job.isCompleted)

            advanceTimeBy(1_000L)
            runCurrent()
            assertEquals(2, polls)
            assertTrue(job.isCompleted)

            advanceTimeBy(5_000L)
            runCurrent()
            assertEquals(2, polls)
        }

    @Test
    fun terminalStatusDoesNotPoll() =
        runTest {
            var polls = 0
            pollReportWhileRunning(
                intervalMillis = 1_000L,
                pollDispatcher = StandardTestDispatcher(testScheduler),
                currentStatus = { "done" },
                onPoll = { polls += 1 },
            )
            assertEquals(0, polls)
        }
}
