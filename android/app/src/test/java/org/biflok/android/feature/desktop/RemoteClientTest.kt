package org.biflok.android.feature.desktop

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class RemoteClientTest {
    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope
    private val sockets = CopyOnWriteArrayList<FakePhoneSocket>()

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    }

    @After
    fun tearDown() {
        scope.cancel()
        server.close()
    }

    private fun enqueueSocket(onHello: (WebSocket) -> Unit = { it.send(RemoteFixtures.server("welcome")) }): FakePhoneSocket {
        val socket = FakePhoneSocket(onHello)
        sockets += socket
        server.enqueue(MockResponse.Builder().webSocketUpgrade(socket).build())
        return socket
    }

    private fun client(
        backoff: List<Long> = listOf(20L, 40L),
        pingMillis: Long = 60_000L,
        cookieJar: CookieJar = CookieJar.NO_COOKIES,
    ): RemoteClient {
        val ids = AtomicInteger()
        return RemoteClient(
            okHttpClient = OkHttpClient.Builder().cookieJar(cookieJar).build(),
            socketUrl = RemoteClient.socketUrl(server.url("/admin/api/")),
            scope = scope,
            clientVersion = "0.1.0",
            backoffMillis = backoff,
            pingIntervalMillis = pingMillis,
            newId = { "id-${ids.incrementAndGet()}" },
        )
    }

    private fun waitFor(
        message: String,
        condition: () -> Boolean,
    ) {
        val deadline = System.currentTimeMillis() + 5_000
        while (!condition()) {
            if (System.currentTimeMillis() > deadline) throw AssertionError("Timed out: $message")
            Thread.sleep(10)
        }
    }

    @Test
    fun helloThenWelcomeThenAttachWithSessionCookie() {
        val socket = enqueueSocket()
        val jar =
            object : CookieJar {
                override fun saveFromResponse(
                    url: HttpUrl,
                    cookies: List<Cookie>,
                ) = Unit

                override fun loadForRequest(url: HttpUrl): List<Cookie> =
                    listOf(
                        Cookie
                            .Builder()
                            .name("biflok_session")
                            .value("s3cret")
                            .domain(url.host)
                            .path("/admin/api")
                            .build(),
                    )
            }
        val client = client(cookieJar = jar)
        client.attach("sess-1")
        client.connect()

        val hello = socket.next()
        assertEquals("hello", hello.type())
        assertEquals(Json.parseToJsonElement(RemoteFixtures.phone("hello")), Json.parseToJsonElement(hello))
        val attach = socket.next()
        assertEquals("""{"type":"attach","session":"sess-1"}""", attach)
        waitFor("welcome") { client.state.value.person == "hugo" }
        assertEquals(RemoteConnection.Connected, client.state.value.connection)

        val upgrade = server.takeRequest()
        assertEquals("/admin/api/desktop/remote", upgrade.url.encodedPath)
        assertTrue(upgrade.headers["Cookie"].orEmpty().contains("biflok_session=s3cret"))
        client.close()
    }

    @Test
    fun sendHelpersWriteEveryPhoneMessage() {
        val socket = enqueueSocket()
        val client = client()
        client.connect()
        assertEquals("hello", socket.next().type())
        waitFor("open") { client.state.value.person != null }

        client.attach("sess-1")
        assertEquals("""{"type":"attach","session":"sess-1"}""", socket.next())
        val turnId = client.sendTurn("  What is on my screen?  ", allowActions = true)
        assertEquals("id-1", turnId)
        assertEquals(
            Json.parseToJsonElement("""{"type":"turn","id":"id-1","text":"What is on my screen?","allow_actions":true,"speak":false}"""),
            Json.parseToJsonElement(socket.next()),
        )
        assertTrue(client.state.value.turnRunning)
        assertTrue(client.cancel("id-1"))
        assertEquals("""{"type":"cancel","re":"id-1"}""", socket.next())
        assertTrue(client.confirm("a1", ok = false))
        assertEquals("""{"type":"confirm","re":"a1","ok":false}""", socket.next())
        assertTrue(client.answer("a2", " Downloads "))
        assertEquals("""{"type":"answer","re":"a2","text":"Downloads"}""", socket.next())
        assertEquals("id-2", client.snapshot())
        assertEquals("""{"type":"snapshot","id":"id-2"}""", socket.next())
        assertEquals("id-2", client.state.value.pendingSnapshotId)
        assertTrue(client.watch(true))
        assertEquals("""{"type":"watch","on":true}""", socket.next())
        assertTrue(client.ping())
        assertEquals("""{"type":"ping"}""", socket.next())
        client.detach()
        assertEquals("""{"type":"detach"}""", socket.next())
        assertNull(client.sendTurn("   ", allowActions = false))
        client.close()
    }

    @Test
    fun sendWhileClosedReturnsFalseAndKeepsStateClean() {
        val client = client()
        assertNull(client.sendTurn("hi", allowActions = false))
        assertEquals(false, client.cancel("t"))
        assertNull(client.snapshot())
        assertNull(client.state.value.turn)
    }

    @Test
    fun serverMessagesFlowThroughTheReducer() {
        val socket =
            enqueueSocket { ws ->
                ws.send(RemoteFixtures.server("welcome"))
                ws.send(RemoteFixtures.server("sessions"))
                ws.send("""{"type":"brand.new","x":1}""")
                ws.send("garbage")
                ws.send(RemoteFixtures.server("confirm.request"))
            }
        val client = client()
        client.connect()
        socket.next()
        waitFor("confirm card") { client.state.value.confirm != null }
        assertEquals(1, client.state.value.sessions.size)
        client.close()
    }

    @Test
    fun pingsEveryInterval() {
        val socket = enqueueSocket()
        val client = client(pingMillis = 50)
        client.connect()
        assertEquals("hello", socket.next().type())
        assertEquals("ping", socket.next().type())
        assertEquals("ping", socket.next().type())
        client.close()
    }

    @Test
    fun reconnectsWithBackoffAndReattaches() {
        val first =
            enqueueSocket { ws ->
                ws.send(RemoteFixtures.server("welcome"))
                ws.close(1011, "restart")
            }
        val second = enqueueSocket()
        val client = client(backoff = listOf(30L, 60L))
        client.attach("sess-1")
        client.connect()
        assertEquals("hello", first.next().type())
        assertEquals("attach", first.next().type())
        assertEquals("hello", second.next().type())
        assertEquals("""{"type":"attach","session":"sess-1"}""", second.next())
        waitFor("connected again") { client.state.value.connection == RemoteConnection.Connected }
        assertEquals(2, server.requestCount)
        client.close()
    }

    @Test
    fun failedUpgradeRetriesFollowingTheBackoff() {
        server.enqueue(MockResponse.Builder().code(503).build())
        server.enqueue(MockResponse.Builder().code(503).build())
        val socket = enqueueSocket()
        val client = client(backoff = listOf(20L, 40L))
        val seen = CopyOnWriteArrayList<RemoteConnection>()
        val job =
            Thread {
                while (!Thread.currentThread().isInterrupted) {
                    seen += client.state.value.connection
                    try {
                        Thread.sleep(2)
                    } catch (_: InterruptedException) {
                        return@Thread
                    }
                }
            }.apply { start() }
        client.connect()
        assertEquals("hello", socket.next().type())
        job.interrupt()
        assertTrue(seen.any { it == RemoteConnection.Reconnecting(1, 20L) })
        assertTrue(seen.any { it == RemoteConnection.Reconnecting(2, 40L) })
        client.close()
    }

    @Test
    fun finalCloseCodesStopReconnecting() {
        listOf(4401, 4403, 4423, 1013).forEach { code ->
            val socket = enqueueSocket { ws -> ws.close(code, "bye") }
            val client = client()
            client.connect()
            socket.next()
            waitFor("closed $code") { client.state.value.connection is RemoteConnection.Closed }
            val closed = client.state.value.connection as RemoteConnection.Closed
            assertEquals(code, closed.code)
            assertEquals(closeReasonText(code), closed.reason)
            Thread.sleep(100)
            assertTrue(client.state.value.connection is RemoteConnection.Closed)
            client.close()
        }
        assertEquals(4, server.requestCount)
    }

    @Test
    fun refusedUpgradeWith401IsFinal() {
        server.enqueue(MockResponse.Builder().code(401).build())
        val client = client()
        client.connect()
        waitFor("closed") { client.state.value.connection is RemoteConnection.Closed }
        assertEquals(4401, (client.state.value.connection as RemoteConnection.Closed).code)
    }

    @Test
    fun releaseOfLastHolderClosesAndDropsFrame() {
        val socket =
            enqueueSocket { ws ->
                ws.send(RemoteFixtures.server("welcome"))
                ws.send(RemoteFixtures.server("frame"))
            }
        val client = client()
        client.acquire()
        client.acquire()
        socket.next()
        waitFor("frame") { client.state.value.frame != null }
        client.release()
        assertNotNull(client.state.value.frame)
        client.release()
        assertNull(client.state.value.frame)
        assertTrue(client.state.value.connection is RemoteConnection.Closed)
    }
}

private fun String.type(): String = (Json.parseToJsonElement(this).jsonObject["type"] as JsonPrimitive).content

internal class FakePhoneSocket(
    private val onHello: (WebSocket) -> Unit,
) : WebSocketListener() {
    val received = LinkedBlockingQueue<String>()

    override fun onOpen(
        webSocket: WebSocket,
        response: Response,
    ) = Unit

    override fun onMessage(
        webSocket: WebSocket,
        text: String,
    ) {
        received += text
        if (text.type() == "hello") onHello(webSocket)
    }

    override fun onClosing(
        webSocket: WebSocket,
        code: Int,
        reason: String,
    ) {
        webSocket.close(1000, null)
    }

    fun next(): String = received.poll(5, TimeUnit.SECONDS) ?: throw AssertionError("No message from the phone")
}
