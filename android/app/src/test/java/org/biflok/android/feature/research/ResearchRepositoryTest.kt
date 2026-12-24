package org.biflok.android.feature.research

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.net.ServerSocket

class ResearchRepositoryTest {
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
    fun adminUsesHiveResearchEndpointsWithExactShapes() =
        runBlocking {
            val repository = harness.repository(isAdmin = true)
            assertEquals(ResearchEndpointFamily.HiveResearch, repository.endpointFamily)

            harness.enqueueFixture("list.json")
            val page = (repository.listReports() as Outcome.Ok).value
            assertEquals(2, page.reports.size)
            assertTrue(page.more)
            val first = page.reports.first()
            assertEquals(45, first.id)
            assertEquals("How do heat pumps perform in Danish winters?", first.question)
            assertEquals("deep", first.depth)
            assertEquals("gathering", first.status)
            assertEquals("2026-12-16T14:30:00+00:00", first.createdAt)
            assertNull(first.finishedAt)
            assertEquals(4, first.stats?.sourcesFound)
            val second = page.reports.last()
            assertEquals(42, second.id)
            assertEquals("done", second.status)
            assertEquals(3, second.stats?.sourcesFound)
            assertEquals(2, second.stats?.sourcesUsed)
            assertEquals(1, second.stats?.claimsDropped)
            assertEquals(42.5, second.stats?.seconds ?: 0.0, 0.001)
            val listRequest = harness.takeRequest()
            assertEquals("GET", listRequest.method)
            assertEquals("/admin/api/hive/research", listRequest.url.encodedPath)
            assertNull(listRequest.url.queryParameter("before"))

            harness.enqueueFixture("list_before.json")
            val older = (repository.listReports(before = 42) as Outcome.Ok).value
            assertEquals(listOf(30), older.reports.map { it.id })
            assertEquals(false, older.more)
            val beforeRequest = harness.takeRequest()
            assertEquals("GET", beforeRequest.method)
            assertEquals("/admin/api/hive/research", beforeRequest.url.encodedPath)
            assertEquals("42", beforeRequest.url.queryParameter("before"))

            harness.enqueueFixture("report.json")
            val detail = (repository.getReport(42) as Outcome.Ok).value
            val report = detail.report
            assertEquals(42, report.id)
            assertEquals("Which heat pumps work best?", report.question)
            assertEquals("normal", report.depth)
            assertEquals("done", report.status)
            assertEquals(
                "## Findings\n\nHeat pumps work well in Danish winters [1].\n\n- Efficient\n- Quiet",
                report.body,
            )
            assertEquals("Heat pumps work well with a good installer.", report.summary)
            assertNull(report.error)
            assertEquals(1, report.stats?.claimsDropped)
            assertEquals(listOf(2, 1), detail.sources.map { it.n })
            assertEquals("https://example.org/heat-pumps/two", detail.sources.first().url)
            assertEquals("Second source", detail.sources.first().title)
            assertEquals("2026-12-16T12:01:00+00:00", detail.sources.first().fetchedAt)
            val firstNotes = detail.sources.first().notes
            assertTrue(firstNotes?.let { it.toString().contains("Tested at -10 C.") } == true)
            val getRequest = harness.takeRequest()
            assertEquals("GET", getRequest.method)
            assertEquals("/admin/api/hive/research/42", getRequest.url.encodedPath)

            harness.enqueueFixture("start.json")
            val started =
                (repository.startReport("Why is the sky blue?", "quick") as Outcome.Ok).value
            assertEquals(46, started.reportId)
            assertEquals("queued", started.status)
            val startRequest = harness.takeRequest()
            assertEquals("POST", startRequest.method)
            assertEquals("/admin/api/hive/research", startRequest.url.encodedPath)
            val startBody = parseBody(startRequest)
            assertEquals(setOf("question", "depth"), startBody.keys)
            assertEquals(JsonPrimitive("Why is the sky blue?"), startBody["question"])
            assertEquals(JsonPrimitive("quick"), startBody["depth"])

            harness.enqueueFixture("cancel.json")
            val cancelled = (repository.cancelReport(42) as Outcome.Ok).value
            assertEquals("cancelled", cancelled.status)
            val cancelRequest = harness.takeRequest()
            assertEquals("POST", cancelRequest.method)
            assertEquals("/admin/api/hive/research/42/cancel", cancelRequest.url.encodedPath)
            assertEquals("{}", bodyText(cancelRequest))

            harness.enqueueFixture("delete.json")
            val deleted = (repository.deleteReport(42) as Outcome.Ok).value
            assertTrue(deleted.ok)
            val deleteRequest = harness.takeRequest()
            assertEquals("DELETE", deleteRequest.method)
            assertEquals("/admin/api/hive/research/42", deleteRequest.url.encodedPath)
            assertTrue(bodyText(deleteRequest).isEmpty())
        }

    @Test
    fun nonAdminUsesTheSameHiveFamilyNotLegacyPlannerMeRoutes() =
        runBlocking {
            val repository = harness.repository(isAdmin = false)
            assertEquals(ResearchEndpointFamily.HiveResearch, repository.endpointFamily)

            harness.enqueueFixture("list.json")
            assertTrue(repository.listReports() is Outcome.Ok)
            val listRequest = harness.takeRequest()
            assertEquals("GET", listRequest.method)
            assertEquals("/admin/api/hive/research", listRequest.url.encodedPath)

            harness.enqueueFixture("report.json")
            assertTrue(repository.getReport(42) is Outcome.Ok)
            val getRequest = harness.takeRequest()
            assertEquals("GET", getRequest.method)
            assertEquals("/admin/api/hive/research/42", getRequest.url.encodedPath)

            harness.enqueueFixture("start.json")
            assertTrue(repository.startReport("A non-admin question", "normal") is Outcome.Ok)
            val startRequest = harness.takeRequest()
            assertEquals("POST", startRequest.method)
            assertEquals("/admin/api/hive/research", startRequest.url.encodedPath)
            assertEquals(setOf("question", "depth"), parseBody(startRequest).keys)

            harness.enqueueFixture("cancel.json")
            assertTrue(repository.cancelReport(42) is Outcome.Ok)
            val cancelRequest = harness.takeRequest()
            assertEquals("POST", cancelRequest.method)
            assertEquals("/admin/api/hive/research/42/cancel", cancelRequest.url.encodedPath)

            harness.enqueueFixture("delete.json")
            assertTrue(repository.deleteReport(42) is Outcome.Ok)
            val deleteRequest = harness.takeRequest()
            assertEquals("DELETE", deleteRequest.method)
            assertEquals("/admin/api/hive/research/42", deleteRequest.url.encodedPath)
            assertTrue(harness.server.requestCount == 5)
        }

    @Test
    fun errorResponsesMapToApiErrors() =
        runBlocking {
            val repository = harness.repository(isAdmin = true)

            harness.enqueueFixture("error_403.json", code = 403)
            assertEquals(
                Outcome.Err(ApiError.Forbidden("You cannot read this research report")),
                repository.getReport(42),
            )

            harness.enqueueFixture("error_404.json", code = 404)
            assertEquals(Outcome.Err(ApiError.NotFound), repository.getReport(999))

            harness.enqueueFixture("error_409.json", code = 409)
            val conflict = repository.startReport("A conflicting question", "normal")
            assertTrue(conflict is Outcome.Err)
            val conflictError = (conflict as Outcome.Err).error
            assertTrue(conflictError is ApiError.Conflict)
            assertEquals("You already have four unfinished research requests", (conflictError as ApiError.Conflict).message)

            harness.enqueueFixture("error_422.json", code = 422)
            assertEquals(
                Outcome.Err(ApiError.Validation("Research question must be 1 to 1000 characters")),
                repository.startReport("", "normal"),
            )

            harness.enqueueFixture("error_500.json", code = 500)
            assertEquals(
                Outcome.Err(ApiError.Server("The report service failed", "trace-research-500")),
                repository.listReports(),
            )
        }

    @Test
    fun offlineFailureMapsToOfflineError() =
        runBlocking {
            val port = ServerSocket(0).use { it.localPort }
            val repository = ResearchRepository(harness.apiClientForUrl("http://localhost:$port"), isAdmin = true)

            assertEquals(Outcome.Err(ApiError.Offline), repository.listReports())
        }

    private fun parseBody(request: mockwebserver3.RecordedRequest): JsonObject =
        BiflokJson.parseToJsonElement(bodyText(request)) as JsonObject

    private fun bodyText(request: mockwebserver3.RecordedRequest): String = request.body?.utf8().orEmpty()
}
