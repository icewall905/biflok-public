package org.biflok.android.core.net

import app.cash.turbine.test
import kotlinx.coroutines.runBlocking
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import java.util.concurrent.TimeUnit

class SseTest {
    private lateinit var server: MockWebServer
    private lateinit var client: OkHttpClient

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        client = OkHttpClient.Builder().build()
    }

    @After
    fun tearDown() {
        client.dispatcher.executorService.shutdown()
        server.close()
    }

    @Test
    fun reconnectsWithLastEventId() =
        runBlocking {
            server.enqueue(
                MockResponse
                    .Builder()
                    .addHeader("Content-Type", "text/event-stream")
                    .body("id: 1\nevent: delta\ndata: {\"text\":\"one\"}\n\n")
                    .build(),
            )
            server.enqueue(
                MockResponse
                    .Builder()
                    .addHeader("Content-Type", "text/event-stream")
                    .body("id: 2\nevent: done\ndata: {\"ok\":true}\n\n")
                    .build(),
            )

            val url = server.url("/admin/api/hive/events")
            val headers = mapOf("Cookie" to "biflok_session=token")
            Sse
                .flow(
                    client = client,
                    url = url,
                    headers = headers,
                    reconnectDelayMillis = 10L,
                ).test {
                    val first = awaitItem()
                    assertEquals("1", first.id)
                    assertEquals("delta", first.event)
                    assertEquals("""{"text":"one"}""", first.data)

                    val second = awaitItem()
                    assertEquals("2", second.id)
                    assertEquals("done", second.event)
                    assertEquals("""{"ok":true}""", second.data)

                    cancelAndIgnoreRemainingEvents()
                }

            val firstRequest = server.takeRequest(2, TimeUnit.SECONDS)!!
            assertNull(firstRequest.headers["Last-Event-ID"])
            assertEquals("biflok_session=token", firstRequest.headers["Cookie"])
            assertEquals("text/event-stream", firstRequest.headers["Accept"])

            val secondRequest = server.takeRequest(2, TimeUnit.SECONDS)!!
            assertEquals("1", secondRequest.headers["Last-Event-ID"])
        }

    @Test
    fun reconnectsAfterConnectionDropWithLastEventId() =
        runBlocking {
            server.enqueue(
                MockResponse
                    .Builder()
                    .addHeader("Content-Type", "text/event-stream")
                    .onResponseBody(mockwebserver3.SocketEffect.CloseSocket())
                    .body("id: 7\nevent: update\ndata: {\"a\":1}\n\n")
                    .build(),
            )
            server.enqueue(
                MockResponse
                    .Builder()
                    .addHeader("Content-Type", "text/event-stream")
                    .body("id: 8\nevent: update\ndata: {\"a\":2}\n\n")
                    .build(),
            )

            val url = server.url("/admin/api/hive/events")
            Sse
                .flow(
                    client = client,
                    url = url,
                    lastEventId = "seed-5",
                    reconnectDelayMillis = 10L,
                ).test {
                    val event = awaitItem()
                    assertEquals("8", event.id)
                    cancelAndIgnoreRemainingEvents()
                }

            val firstRequest = server.takeRequest(2, TimeUnit.SECONDS)!!
            assertEquals("seed-5", firstRequest.headers["Last-Event-ID"])
            val secondRequest = server.takeRequest(2, TimeUnit.SECONDS)!!
            assertEquals("seed-5", secondRequest.headers["Last-Event-ID"])
        }
}
