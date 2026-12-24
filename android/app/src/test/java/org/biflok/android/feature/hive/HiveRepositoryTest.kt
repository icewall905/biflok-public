package org.biflok.android.feature.hive

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class HiveRepositoryTest {
    private lateinit var harness: HiveTestHarness

    @Before
    fun setUp() {
        harness = HiveTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun adminLoadsLiveAndParsesBeesCountsActivity() =
        runBlocking {
            harness.enqueueFixture("live_admin.json")

            val outcome = harness.repository.loadHive(isAdmin = true)

            val snapshot = (outcome as Outcome.Ok).value
            assertTrue(snapshot.adminEndpoint)
            assertFalse(snapshot.paused)
            assertEquals(3, snapshot.bees.size)
            assertEquals(4, snapshot.counts.runsToday)
            assertEquals(1, snapshot.counts.needsYou)
            assertEquals("2026-12-16T17:15:00Z", snapshot.now)
            val scout = snapshot.bees.first { it.id == "scout" }
            assertEquals("running", scout.state)
            assertEquals("Checking releases", scout.text)
            assertEquals("curious", scout.mood)
            assertEquals(501L, scout.runId)
            assertEquals(11L, scout.automationId)
            assertEquals("2026-12-16T17:30:00Z", scout.nextRunAt)
            assertEquals("pet", snapshot.bees.first { it.id == "pip" }.kind)

            val request = harness.server.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/live", request.url.encodedPath)
        }

    @Test
    fun nonAdminLoadsBeesAndKeepsOwnerVisibility() =
        runBlocking {
            harness.enqueueFixture("bees_non_admin.json")

            val outcome = harness.repository.loadHive(isAdmin = false)

            val snapshot = (outcome as Outcome.Ok).value
            assertFalse(snapshot.adminEndpoint)
            assertFalse(snapshot.paused)
            assertEquals(2, snapshot.bees.size)
            assertEquals("hugo", snapshot.bees.first { it.id == "scout" }.ownerPerson)
            assertEquals("alex", snapshot.bees.first { it.id == "archivist" }.ownerPerson)

            val request = harness.server.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/bees", request.url.encodedPath)
        }

    @Test
    fun beeDetailParsesFullDefinition() =
        runBlocking {
            harness.enqueueFixture("bee.json")

            val bee = (harness.repository.getBee("scout") as Outcome.Ok).value

            assertEquals("Scout", bee.name)
            assertEquals("scout", bee.role)
            assertEquals("Keeps an eye on things", bee.tagline)
            assertEquals("You watch releases and report changes.\n\n- Be concise.", bee.prompt)
            assertEquals(listOf("release notes", "summaries"), bee.skills)
            assertEquals(listOf("web.*", "board.read"), bee.toolGrants)
            assertEquals(bee.toolGrants, bee.tools)
            assertEquals(120, bee.budget?.maxSeconds)
            assertEquals(2, bee.rev)
            assertEquals("hugo", bee.ownerPerson)

            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/bees/scout", request.url.encodedPath)
        }

    @Test
    fun beeRunsParsesPagingAndDuration() =
        runBlocking {
            harness.enqueueFixture("bee_runs.json")

            val page = (harness.repository.getBeeRuns("scout", before = 500L) as Outcome.Ok).value

            assertEquals(2, page.runs.size)
            assertTrue(page.more)
            val first = page.runs.first()
            assertEquals(501L, first.id)
            assertEquals("Release watch", first.automationTitle)
            assertEquals(4200.5, first.durationMs ?: 0.0, 0.001)
            assertEquals("success", first.outcome)
            assertEquals("The source timed out", page.runs.last().error)

            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/bees/scout/runs", request.url.encodedPath)
            assertEquals("30", request.url.queryParameter("limit"))
            assertEquals("500", request.url.queryParameter("before"))
        }

    @Test
    fun beeLifeParsesJournalThreadsAndStory() =
        runBlocking {
            harness.enqueueFixture("bee_life.json")

            val life = (harness.repository.getBeeLife("scout") as Outcome.Ok).value

            assertEquals("curious", life.mood)
            assertEquals(listOf("release notes", "clean changelogs"), life.interests)
            assertTrue(life.story.contains("Scout"))
            assertEquals(1, life.threads.size)
            assertEquals(2, life.journal.size)
            assertEquals("observation", life.journal.first().kind)
            assertEquals(501L, life.journal.first().runId)

            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/bees/scout/life", request.url.encodedPath)
        }

    @Test
    fun beeHistoryParsesRevisionsAndDiff() =
        runBlocking {
            harness.enqueueFixture("bee_history.json")

            val history = (harness.repository.getBeeHistory("scout") as Outcome.Ok).value

            assertEquals("scout", history.id)
            assertEquals(2, history.revisions.size)
            val latest = history.revisions.first()
            assertEquals(2, latest.rev)
            assertEquals("Tune schedule", latest.reason)
            assertEquals(listOf("prompt"), latest.diff?.changedFields)
            assertEquals(1, latest.diff?.previousRev)
            assertNotNull(latest.body)
            assertNull(history.revisions.last().diff)

            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/bees/scout/history", request.url.encodedPath)
        }

    @Test
    fun runDetailParsesOutcomeTimingsStepsAndMarkdown() =
        runBlocking {
            harness.enqueueFixture("run_detail.json")

            val run = (harness.repository.getRun(501L) as Outcome.Ok).value

            assertEquals(501L, run.id)
            assertEquals("Release watch", run.automationTitle)
            assertEquals("success", run.outcome)
            assertEquals(4200.5, run.durationMs ?: 0.0, 0.001)
            assertEquals(2, run.toolCalls)
            assertEquals(320, run.tokensIn)
            assertTrue(run.summary.orEmpty().contains("**v2.1**"))
            assertEquals(3, run.steps.size)
            val tool = run.steps.first { it.kind == "tool" }
            assertEquals("web_search", tool.name)
            assertEquals(true, tool.ok)
            assertEquals(
                JsonPrimitive("one match"),
                tool.detail?.jsonObject?.get("result"),
            )
            assertEquals(false, run.steps.last().ok)

            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/runs/501", request.url.encodedPath)
        }

    @Test
    fun automationsForBeeSendsQueryAndParsesSummary() =
        runBlocking {
            harness.enqueueFixture("automations_bee.json")

            val response = (harness.repository.getAutomationsForBee("scout") as Outcome.Ok).value

            assertEquals(2, response.automations.size)
            val first = response.automations.first()
            assertEquals("Release watch", first.title)
            assertEquals("active", first.status)
            assertEquals("success", first.lastOutcome)
            assertEquals("2026-12-17T08:00:00Z", first.nextRunAt)
            assertEquals("FREQ=DAILY;BYHOUR=9;BYMINUTE=0", first.trigger?.rrule)
            assertEquals("Only when you run it", triggerWords(response.automations.last().trigger))

            val request = harness.server.takeRequest()
            assertEquals("/admin/api/hive/automations", request.url.encodedPath)
            assertEquals("scout", request.url.queryParameter("bee"))
        }

    @Test
    fun pauseAllSendsPutWithPausedBody() =
        runBlocking {
            harness.enqueueFixture("pause_response.json")

            val paused = (harness.repository.setPaused(true) as Outcome.Ok).value

            assertTrue(paused)
            val request = harness.server.takeRequest()
            assertEquals("PUT", request.method)
            assertEquals("/admin/api/hive/pause", request.url.encodedPath)
            val body = BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject
            assertEquals(JsonPrimitive(true), body["paused"])
        }

    @Test
    fun notFoundMapsToApiErrorNotFound() =
        runBlocking {
            harness.enqueueJson(404, """{"detail":"Bee not found"}""")

            val outcome = harness.repository.getBee("missing")

            assertEquals(Outcome.Err(ApiError.NotFound), outcome)
        }
}
