package org.biflok.android.feature.automations

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class AutomationsRepositoryTest {
    private lateinit var harness: AutomationsTestHarness

    @Before
    fun setUp() {
        harness = AutomationsTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    private fun bodyOf(request: mockwebserver3.RecordedRequest): JsonObject =
        BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject

    @Test
    fun listParsesFixtureAndUsesAutomationsEndpoint() =
        runBlocking {
            harness.enqueueFixture("automations_list.json")

            val response = (harness.repository().listAutomations() as Outcome.Ok).value

            assertEquals(3, response.automations.size)
            val watch = response.automations.first()
            assertEquals(11L, watch.id)
            assertEquals("release-watch", watch.slug)
            assertEquals("hugo", watch.personKey)
            assertEquals("Release watch", watch.title)
            assertEquals("scout", watch.beeId)
            assertEquals("active", watch.status)
            assertEquals("success", watch.lastOutcome)
            assertEquals("2026-12-17T08:00:00Z", watch.nextRunAt)
            assertEquals(2, watch.rev)
            assertEquals(listOf("web_search"), watch.tools)
            assertEquals("schedule", watch.trigger?.type)
            assertEquals("FREQ=DAILY;BYHOUR=9;BYMINUTE=0", watch.trigger?.rrule)
            assertEquals("notify", watch.delivery?.mode)
            assertEquals(120, watch.budget?.maxSeconds)
            assertEquals(4, watch.budget?.maxToolCalls)
            assertTrue(watch.recentRuns().isEmpty())

            val manual = response.automations[1]
            assertNull(manual.lastRunAt)
            assertNull(manual.nextRunAt)
            assertNull(manual.lastOutcome)
            assertNull(manual.consecutiveFailures)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/automations", request.url.encodedPath)
            assertNull(request.url.query)
        }

    @Test
    fun detailParsesFixtureAndEmbeddedRecentRuns() =
        runBlocking {
            harness.enqueueFixture("automation_detail.json")

            val detail = (harness.repository().getAutomation("release-watch") as Outcome.Ok).value

            assertEquals(11L, detail.id)
            assertEquals("Release watch", detail.title)
            assertEquals("active", detail.status)
            assertEquals(2, detail.rev)
            assertEquals("2026-12-17T08:00:00Z", detail.nextRunAt)
            assertEquals("Check releases and report changes.", detail.instruction)
            val runs = detail.recentRuns()
            assertEquals(1, runs.size)
            assertEquals(501L, runs.single().id)
            assertEquals(4200.5, runs.single().durationMs ?: 0.0, 0.001)
            assertEquals("Found v2.1.", runs.single().summary)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/automations/release-watch", request.url.encodedPath)
        }

    @Test
    fun runsSendsLimitAndBeforePaging() =
        runBlocking {
            harness.enqueueFixture("automation_runs.json")

            val page = (harness.repository().runs("11", before = 503L) as Outcome.Ok).value

            assertEquals(2, page.runs.size)
            assertTrue(page.more)
            assertEquals(502L, page.runs.first().id)
            assertEquals("manual", page.runs.first().triggerKind)
            assertEquals("Nothing new.", page.runs.first().summary)
            assertEquals("schedule", page.runs.last().triggerKind)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/automations/11/runs", request.url.encodedPath)
            assertEquals("30", request.url.queryParameter("limit"))
            assertEquals("503", request.url.queryParameter("before"))

            harness.enqueueFixture("automation_runs.json")
            harness.repository().runs("11")
            val firstPage = harness.takeRequest()
            assertEquals("30", firstPage.url.queryParameter("limit"))
            assertNull(firstPage.url.queryParameter("before"))
        }

    @Test
    fun runNowPostsEmptyJsonBodyAndParsesQueuedResponse() =
        runBlocking {
            harness.enqueueFixture("run_now.json")

            val result = (harness.repository().runNow("11") as Outcome.Ok).value

            assertTrue(result.queued == true)
            assertEquals(11L, result.id)
            assertEquals(11L, result.automationId)
            assertEquals("dispatcher", result.via)
            assertEquals("manual", result.triggerKind)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/hive/automations/11/run-now", request.url.encodedPath)
            assertTrue(bodyOf(request).isEmpty())
        }

    @Test
    fun pauseAndResumePostBaseRevBodiesAndParseStatus() =
        runBlocking {
            harness.enqueueFixture("pause.json")
            val paused = (harness.repository().pause("11", baseRev = 2) as Outcome.Ok).value
            assertEquals(11L, paused.id)
            assertEquals(3, paused.rev)
            assertEquals("pause", paused.op)
            assertEquals("paused", paused.status)

            val pauseRequest = harness.takeRequest()
            assertEquals("POST", pauseRequest.method)
            assertEquals("/admin/api/hive/automations/11/pause", pauseRequest.url.encodedPath)
            assertEquals(JsonPrimitive(2), bodyOf(pauseRequest)["base_rev"])

            harness.enqueueFixture("resume.json")
            val resumed = (harness.repository().resume("11", baseRev = 3) as Outcome.Ok).value
            assertEquals(4, resumed.rev)
            assertEquals("resume", resumed.op)
            assertEquals("active", resumed.status)

            val resumeRequest = harness.takeRequest()
            assertEquals("POST", resumeRequest.method)
            assertEquals("/admin/api/hive/automations/11/resume", resumeRequest.url.encodedPath)
            assertEquals(JsonPrimitive(3), bodyOf(resumeRequest)["base_rev"])

            harness.enqueueFixture("pause.json")
            harness.repository().pause("11")
            val noRevRequest = harness.takeRequest()
            assertFalse(bodyOf(noRevRequest).containsKey("base_rev"))
        }

    @Test
    fun httpErrorsMapToApiErrors() =
        runBlocking {
            val repo = harness.repository()

            harness.enqueueFixture("error_409.json", code = 409)
            val conflict = repo.pause("11", baseRev = 1) as Outcome.Err
            val conflictError = conflict.error as ApiError.Conflict
            assertEquals(
                "Someone changed this since the page loaded. Reload and try again.",
                conflictError.message,
            )
            assertEquals(JsonPrimitive(3), conflictError.detail?.jsonObject?.get("rev"))
            assertTrue(conflictError.detail?.jsonObject?.get("updated_by") != null)

            harness.enqueueFixture("error_422.json", code = 422)
            assertEquals(
                Outcome.Err(ApiError.Validation("This automation needs an active bee.")),
                repo.pause("11", baseRev = 1),
            )

            harness.enqueueFixture("error_403.json", code = 403)
            assertEquals(
                Outcome.Err(ApiError.Forbidden("Administrator access required")),
                repo.listAutomations(),
            )

            harness.enqueueFixture("error_404.json", code = 404)
            assertEquals(Outcome.Err(ApiError.NotFound), repo.getAutomation("missing"))

            harness.enqueueFixture("error_500.json", code = 500)
            assertEquals(
                Outcome.Err(ApiError.Server("Database unavailable", "7")),
                repo.runNow("11"),
            )
        }

    @Test
    fun networkFailureMapsToOffline() =
        runBlocking {
            val repo = harness.repository()
            harness.server.close()

            assertEquals(Outcome.Err(ApiError.Offline), repo.listAutomations())
            assertEquals(Outcome.Err(ApiError.Offline), repo.getAutomation("11"))
        }

    @Test
    fun triggerWordsAndPlainSummaryMatchConsoleCopy() {
        val daily =
            AutomationDto(
                id = 1,
                title = "Daily",
                beeId = "Scout",
                trigger = AutomationTriggerDto(type = "schedule", rrule = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"),
                delivery = AutomationDeliveryDto(mode = "notify"),
                condition = "change",
            )
        assertEquals("Every day at 09:00", triggerWords(daily.trigger))
        assertEquals("Scout runs every day at 09:00 and tells you when there is something new.", plainSummary(daily))

        val weekly =
            AutomationTriggerDto(
                type = "schedule",
                rrule = "FREQ=WEEKLY;BYDAY=MO,TH;BYHOUR=18;BYMINUTE=30",
            )
        assertEquals("Mon and Thu at 18:30", triggerWords(weekly))
        assertEquals("Every 2 hours", triggerWords(AutomationTriggerDto(type = "schedule", rrule = "FREQ=HOURLY;INTERVAL=2")))
        assertEquals("Every minute", triggerWords(AutomationTriggerDto(type = "schedule", rrule = "FREQ=MINUTELY")))
        assertEquals(
            "Every month at 08:05",
            triggerWords(
                AutomationTriggerDto(
                    type = "schedule",
                    rrule = "FREQ=MONTHLY;BYHOUR=8;BYMINUTE=5",
                ),
            ),
        )
        assertEquals("Only when you run it", triggerWords(AutomationTriggerDto(type = "manual")))
        assertEquals("When its webhook is called", triggerWords(AutomationTriggerDto(type = "webhook")))
        assertEquals("No trigger", triggerWords(null))
        assertEquals(
            "Scout runs only when you start it and keeps the result quietly.",
            plainSummary(
                daily.copy(
                    trigger = AutomationTriggerDto(type = "manual"),
                    delivery = AutomationDeliveryDto(mode = "silent"),
                ),
            ),
        )
    }

    @Test
    fun sortAutomationsPutsNeedsYouThenActiveThenPaused() {
        val items =
            listOf(
                AutomationDto(id = 1, status = "paused", updatedAt = "2026-12-16T10:00:00Z"),
                AutomationDto(id = 2, status = "active", updatedAt = "2026-12-16T09:00:00Z"),
                AutomationDto(id = 3, status = "needs_you", updatedAt = "2026-12-16T08:00:00Z"),
                AutomationDto(id = 4, status = "active", updatedAt = "2026-12-16T11:00:00Z"),
            )

        assertEquals(listOf(3L, 4L, 2L, 1L), sortAutomations(items).map { it.id })
    }
}
