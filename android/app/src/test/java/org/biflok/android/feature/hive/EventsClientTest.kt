package org.biflok.android.feature.hive

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.onEach
import kotlinx.coroutines.flow.onStart
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonPrimitive
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.TimeUnit

class EventsClientTest {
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
    fun parsesKnownKindsAndResetAndIgnoresUnknownOrBadJson() {
        val event =
            parseHiveEvent(
                "bee.state",
                """{"id":"7","kind":"bee.state","at":"2026-12-16T17:05:00Z","data":{"bee_id":"scout"}}""",
            )
        checkNotNull(event)
        assertEquals("bee.state", event.kind)
        assertEquals("7", event.id)
        assertEquals("2026-12-16T17:05:00Z", event.at)
        assertEquals(JsonPrimitive("scout"), event.data["bee_id"]?.jsonPrimitive)
        assertFalse(event.isReset)

        val reset = checkNotNull(parseHiveEvent("reset", "{}"))
        assertTrue(reset.isReset)
        assertNull(parseHiveEvent("unknown.kind", "{}"))
        assertNull(parseHiveEvent("run.started", "not json"))
        assertNull(parseHiveEvent(null, "{}"))

        val bare = checkNotNull(parseHiveEvent("run.finished", """{"bee_id":"scout"}"""))
        assertEquals(JsonPrimitive("scout"), bare.data["bee_id"]?.jsonPrimitive)
    }

    @Test
    fun debouncesBurstFromSseStreamIntoOneRefresh() =
        runBlocking {
            harness.enqueueSse("events_stream.sse")
            val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
            val client =
                EventsClient(
                    apiClient = harness.apiClient,
                    scope = scope,
                    reconnectDelayMillis = 500L,
                    debounceMillis = 150L,
                )
            val refreshes = mutableListOf<HiveEvent>()
            val started = CompletableDeferred<Unit>()
            val collector =
                launch(Dispatchers.IO) {
                    client
                        .debouncedRefresh()
                        .onEach { synchronized(refreshes) { refreshes += it } }
                        .onStart { started.complete(Unit) }
                        .collect {}
                }
            started.await()
            // onStart runs before debounce subscribes upstream; start only once it is listening.
            withTimeout(5_000L) { client.subscriberCount.first { it > 0 } }
            client.start()

            withTimeout(5_000L) {
                while (synchronized(refreshes) { refreshes.isEmpty() }) delay(20L)
            }
            delay(250L)

            assertEquals(1, refreshes.size)
            assertEquals("run.finished", refreshes.single().kind)
            assertEquals("102", refreshes.single().id)
            val request = harness.server.takeRequest(2, TimeUnit.SECONDS)!!
            assertEquals("/admin/api/hive/events", request.url.encodedPath)
            assertEquals("text/event-stream", request.headers["Accept"])

            collector.cancelAndJoin()
            client.close()
        }

    @Test
    fun reconnectSendsLastEventIdHeader() =
        runBlocking {
            harness.enqueueSseBody(
                """
                id: 201
                event: bee.state
                data: {"id":"201","kind":"bee.state","data":{"bee_id":"scout"}}

                """.trimIndent() + "\n\n",
            )
            harness.enqueueSseBody(
                """
                id: 202
                event: hive.paused
                data: {"id":"202","kind":"hive.paused","data":{"paused":true}}

                """.trimIndent() + "\n\n",
            )
            val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
            val client =
                EventsClient(
                    apiClient = harness.apiClient,
                    scope = scope,
                    reconnectDelayMillis = 50L,
                    debounceMillis = 500L,
                )
            val events = mutableListOf<HiveEvent>()
            val started = CompletableDeferred<Unit>()
            val collector =
                launch(Dispatchers.IO) {
                    client
                        .events
                        .onEach { events += it }
                        .onStart { started.complete(Unit) }
                        .collect {}
                }
            started.await()
            client.start()

            withTimeout(5_000L) {
                while (events.size < 2) delay(20L)
            }

            assertEquals("201", events[0].id)
            assertEquals("202", events[1].id)
            val first = harness.server.takeRequest(2, TimeUnit.SECONDS)!!
            assertNull(first.headers["Last-Event-ID"])
            val second = harness.server.takeRequest(2, TimeUnit.SECONDS)!!
            assertEquals("201", second.headers["Last-Event-ID"])

            collector.cancelAndJoin()
            client.close()
        }

    @Test
    fun startAndStopControlTheStream() =
        runBlocking {
            harness.enqueueSseBody(": ping\n\n")
            val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
            val client =
                EventsClient(
                    apiClient = harness.apiClient,
                    scope = scope,
                    reconnectDelayMillis = 5_000L,
                    debounceMillis = 100L,
                )
            assertFalse(client.isRunning())

            client.start()
            harness.server.takeRequest(2, TimeUnit.SECONDS)
            assertTrue(client.isRunning())
            client.start()
            assertTrue(client.isRunning())

            client.stop()
            withTimeout(2_000L) {
                while (client.isRunning()) delay(10L)
            }
            assertFalse(client.isRunning())
            client.close()
        }
}
