package org.biflok.android.feature.health

import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import mockwebserver3.RecordedRequest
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

class HealthRepositoryTest {
    private lateinit var harness: HealthTestHarness

    @Before
    fun setUp() {
        harness = HealthTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    private fun bodyOf(request: RecordedRequest): JsonObject = BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject

    @Test
    fun overviewParsesFixtureAndUsesConsoleRoute() =
        runBlocking {
            harness.enqueue("overview.json")

            val overview = (harness.repository().overview() as Outcome.Ok).value

            assertEquals("alex", overview.profile["person_key"]?.jsonPrimitive?.contentOrNull)
            assertTrue(overview.connection.getValue("healthhub"))
            assertFalse(overview.connection.getValue("lifehub_mcp"))
            assertEquals(67.5, overview.today.weight ?: 0.0, 0.0001)
            assertEquals(255.0, overview.today.kcalIn ?: 0.0, 0.0001)
            assertEquals(1900.0, overview.today.kcalTarget ?: 0.0, 0.0001)
            assertNull(overview.today.steps)
            assertEquals("logging_gap", overview.trackGuard.single().id)
            assertEquals("morning", overview.routines.first().routine)
            assertEquals("2026-12-22T06:00:00+00:00", overview.routines.first().nextDue)
            assertEquals("Reach 60", overview.goals.single().title)
            assertEquals(42.5, overview.goals.single().progressPct ?: 0.0, 0.0001)

            val request = harness.takeRequest()
            assertEquals("/admin/api/health/overview", request.url.encodedPath)
            assertNull(request.url.queryParameter("person"))
            assertNull(request.headers["Authorization"])
        }

    @Test
    fun routinesUpdateConflictAndDryRunUseConsoleShapes() =
        runBlocking {
            val repo = harness.repository()
            harness.enqueue("routines.json")
            val rows = (repo.routines() as Outcome.Ok).value
            val listRequest = harness.takeRequest()
            assertEquals("/admin/api/health/routines", listRequest.url.encodedPath)
            assertEquals("07:00", rows.single().atTime)
            assertEquals(4, rows.single().version)

            harness.enqueue("routine.json")
            val update =
                HealthRoutineUpdateRequest(
                    version = 4,
                    enabled = false,
                    atTime = "08:30",
                    delivery = "inbox",
                    config = JsonObject(emptyMap()),
                )
            val saved = (repo.updateRoutine("morning", update) as Outcome.Ok).value
            val put = harness.takeRequest()
            assertEquals("PUT", put.method)
            assertEquals("/admin/api/health/routines/morning", put.url.encodedPath)
            val putBody = bodyOf(put)
            assertEquals("4", putBody["version"]?.jsonPrimitive?.contentOrNull)
            assertEquals("false", putBody["enabled"]?.jsonPrimitive?.contentOrNull)
            assertFalse(saved.enabled)
            assertEquals(5, saved.version)

            harness.enqueue("conflict.json", code = 409)
            val conflict = repo.updateRoutine("morning", update)
            assertTrue(conflict is Outcome.Err)
            val conflictError = (conflict as Outcome.Err).error
            assertTrue(conflictError is ApiError.Conflict)
            assertEquals("Version conflict", (conflictError as ApiError.Conflict).message)
            harness.takeRequest()

            harness.enqueue("run.json")
            val run = (repo.runRoutine("morning", dryRun = true) as Outcome.Ok).value
            val runRequest = harness.takeRequest()
            assertEquals("/admin/api/health/routines/morning/run", runRequest.url.encodedPath)
            assertEquals("true", bodyOf(runRequest)["dry_run"]?.jsonPrimitive?.contentOrNull)
            assertEquals("dry_run", run["status"]?.jsonPrimitive?.contentOrNull)
        }

    @Test
    fun activityEntriesAndMemoryUseConsoleRoutes() =
        runBlocking {
            val repo = harness.repository()
            harness.enqueue("activity.json")
            val activity = (repo.activity(limit = 50) as Outcome.Ok).value
            val activityRequest = harness.takeRequest()
            assertEquals("/admin/api/health/activity", activityRequest.url.encodedPath)
            assertEquals("50", activityRequest.url.queryParameter("limit"))
            assertNull(activityRequest.url.queryParameter("cursor"))
            assertEquals(7, activity.entries.size)
            assertEquals(
                "chat_turn",
                activity.entries
                    .first()["kind"]
                    ?.jsonPrimitive
                    ?.contentOrNull,
            )

            harness.enqueue("", body = "{}")
            val submitted =
                repo.submitEntry(
                    kind = "weight",
                    fields = mapOf("date" to "2026-12-21", "weight_kg" to "67.4"),
                    idempotencyKey = "entry-key-1",
                )
            assertTrue(submitted is Outcome.Ok)
            val entryRequest = harness.takeRequest()
            assertEquals("/admin/api/health/entries/weight", entryRequest.url.encodedPath)
            assertEquals("entry-key-1", entryRequest.headers["Idempotency-Key"])
            val form = checkNotNull(entryRequest.body).utf8()
            assertTrue(form.contains("date=2026-12-21") && form.contains("weight_kg=67.4"))
            assertTrue(checkNotNull(entryRequest.headers["Content-Type"]).startsWith("application/x-www-form-urlencoded"))

            harness.enqueue("", body = "{\"deleted\":\"salt\"}")
            repo.deleteMemory("salt")
            val memoryRequest = harness.takeRequest()
            assertEquals("/admin/api/health/memory/salt", memoryRequest.url.encodedPath)
            assertNull(memoryRequest.headers["Authorization"])
        }

    @Test
    fun chatStreamsProgressDeltasAndDoneWithoutClientHistory() =
        runBlocking {
            harness.enqueue("chat.sse", contentType = "text/event-stream")
            val events = harness.repository().streamChat("Hello", listOf("data:image/png;base64,abc")).toList()

            assertEquals(4, events.size)
            assertEquals(HealthChatEvent.Delta("Checking your day.", "progress"), events[0])
            assertEquals(HealthChatEvent.Delta("Hi "), events[1])
            assertEquals(HealthChatEvent.Delta("there"), events[2])
            assertEquals(HealthChatEvent.Done(traceId = 7, silent = false), events[3])

            val request = harness.takeRequest()
            assertEquals("/admin/api/health/chat", request.url.encodedPath)
            assertEquals("text/event-stream", request.headers["Accept"])
            val body = bodyOf(request)
            assertEquals("Hello", body["text"]?.jsonPrimitive?.contentOrNull)
            assertEquals(1, body["images"]?.jsonArray?.size)
            assertNull(body["history"])
            assertNull(request.headers["Authorization"])
        }

    @Test
    fun chatMapsErrorEventHttpFailureAndMalformedData() =
        runBlocking {
            harness.enqueue("chat_error.sse", contentType = "text/event-stream")
            val errorEvents = harness.repository().streamChat("hi").toList()
            assertEquals(listOf(HealthChatEvent.Error("HealthHub could not be read just now.")), errorEvents)
            harness.takeRequest()

            harness.enqueue("", code = 403, body = "{\"detail\":\"Not your person\"}")
            val forbidden = runCatching { harness.repository().streamChat("hi").toList() }.exceptionOrNull()
            assertTrue(forbidden is HealthStreamException)
            assertEquals(ApiError.Forbidden("Not your person"), (forbidden as HealthStreamException).error)
            harness.takeRequest()

            harness.enqueue("", contentType = "text/event-stream", body = "event: delta\ndata: not-json\n\n")
            val malformed = runCatching { harness.repository().streamChat("hi").toList() }.exceptionOrNull()
            assertTrue(malformed is HealthStreamException)
            assertTrue((malformed as HealthStreamException).error is ApiError.Server)
            harness.takeRequest()
            Unit
        }
}
