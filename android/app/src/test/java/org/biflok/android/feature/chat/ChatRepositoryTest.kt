package org.biflok.android.feature.chat

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.OkHttpClient
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.SessionEvents
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.util.concurrent.TimeUnit

class ChatRepositoryTest {
    private lateinit var server: MockWebServer
    private lateinit var api: ApiClient

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        api =
            ApiClient(
                serverUrl = server.url("/").toString(),
                cookieJar = NoopCookieJar,
                sessionEvents = SessionEvents(),
                enableLogging = false,
                retryDelayMillis = 1,
            )
    }

    @After
    fun tearDown() {
        server.close()
    }

    private fun repository(): ChatRepository = ChatRepository { api }

    private fun sseResponse(fixture: String): MockResponse =
        MockResponse
            .Builder()
            .addHeader("Content-Type", "text/event-stream")
            .body(ChatFixtures.text(fixture))
            .build()

    private fun jsonResponse(
        code: Int,
        fixture: String,
    ): MockResponse =
        MockResponse
            .Builder()
            .code(code)
            .addHeader("Content-Type", "application/json")
            .body(ChatFixtures.text(fixture))
            .build()

    @Test
    fun requestFixtureMatchesDto() {
        val decoded =
            BiflokJson.decodeFromString(
                ChatRequest.serializer(),
                ChatFixtures.text("chat_request.json"),
            )
        assertEquals("What is two plus two?", decoded.text)
        assertEquals("conv-abc123", decoded.conversationId)
        assertEquals(2, decoded.history.size)
        assertEquals("user", decoded.history[0].role)
        assertEquals("assistant", decoded.history[1].role)
        assertEquals(1, decoded.images.size)
        assertTrue(decoded.images[0].startsWith("data:image/jpeg;base64,"))
    }

    @Test
    fun streamsDeltasAndDoneAndSendsConsoleRequestBody() =
        runBlocking {
            server.enqueue(sseResponse("chat_stream_delta_done.sse"))
            val request =
                ChatRequest(
                    text = "What is two plus two?",
                    conversationId = "conv-abc123",
                    history =
                        listOf(
                            ChatHistoryMessage("user", "Hello"),
                            ChatHistoryMessage("assistant", "Hi!"),
                        ),
                    images = listOf("data:image/jpeg;base64,AAAA"),
                )

            val events = withTimeout(15_000) { repository().streamTurn(request).toList() }

            assertEquals(3, events.size)
            assertEquals(ChatTurnEvent.Delta("Two"), events[0])
            assertEquals(ChatTurnEvent.Delta(" plus two is four."), events[1])
            val done = (events[2] as ChatTurnEvent.Done).done
            assertEquals("conv-abc123", done.conversationId)
            assertEquals(42L, done.traceId)
            assertEquals("11111111-2222-3333-4444-555555555555", done.turnId)
            assertEquals(false, done.silent)

            val recorded = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
            assertEquals("POST", recorded.method)
            assertEquals("/admin/api/me/chat", recorded.url.encodedPath)
            assertEquals("text/event-stream", recorded.headers["Accept"])
            assertTrue(recorded.headers["Content-Type"].orEmpty().startsWith("application/json"))
            val body =
                BiflokJson.parseToJsonElement(checkNotNull(recorded.body).utf8()) as JsonObject
            assertEquals("What is two plus two?", body["text"]?.jsonPrimitive?.content)
            assertEquals("conv-abc123", body["conversation_id"]?.jsonPrimitive?.content)
            assertEquals(
                listOf("Hello", "Hi!"),
                body["history"]?.jsonArray?.map { it.jsonObject["content"]?.jsonPrimitive?.content },
            )
            assertEquals(
                listOf("user", "assistant"),
                body["history"]?.jsonArray?.map { it.jsonObject["role"]?.jsonPrimitive?.content },
            )
            assertEquals(
                listOf("data:image/jpeg;base64,AAAA"),
                body["images"]?.jsonArray?.map { it.jsonPrimitive.content },
            )
        }

    @Test
    fun progressDeltasCarryPhase() =
        runBlocking {
            server.enqueue(sseResponse("chat_stream_progress.sse"))
            val events =
                withTimeout(15_000) {
                    repository().streamTurn(ChatRequest(text = "What is two plus two?")).toList()
                }
            assertEquals(
                ChatTurnEvent.Delta("Checking the answer", phase = "progress"),
                events[0],
            )
            assertEquals(ChatTurnEvent.Delta("Two plus two is four."), events[1])
            assertTrue(events[2] is ChatTurnEvent.Done)
        }

    @Test
    fun silentDoneIsReported() =
        runBlocking {
            server.enqueue(sseResponse("chat_stream_silent.sse"))
            val events =
                withTimeout(15_000) {
                    repository().streamTurn(ChatRequest(text = "What is two plus two?")).toList()
                }
            assertEquals(1, events.size)
            val done = (events[0] as ChatTurnEvent.Done).done
            assertTrue(done.silent)
            assertEquals("conv-abc123", done.conversationId)
            assertNull(done.traceId)
        }

    @Test
    fun errorEventBecomesErrorWithTraceId() =
        runBlocking {
            server.enqueue(sseResponse("chat_stream_error.sse"))
            val events =
                withTimeout(15_000) {
                    repository().streamTurn(ChatRequest(text = "What is two plus two?")).toList()
                }
            assertEquals(2, events.size)
            assertEquals(ChatTurnEvent.Delta("Partial"), events[0])
            val error = events[1] as ChatTurnEvent.Error
            assertEquals("Conversation model unavailable", error.message)
            assertEquals(7L, error.traceId)
        }

    @Test
    fun slowCollectorReceivesMoreThan64DeltasAndDoneWithoutDroppingAny() =
        runBlocking {
            val deltaCount = 120
            val body =
                buildString {
                    repeat(deltaCount) { index ->
                        append("event: delta\ndata: {\"text\":\"d$index\"}\n\n")
                    }
                    append(
                        "event: done\ndata: " +
                            "{\"conversation_id\":\"conv-many\",\"trace_id\":77,\"silent\":false}\n\n",
                    )
                }
            server.enqueue(
                MockResponse
                    .Builder()
                    .addHeader("Content-Type", "text/event-stream")
                    .body(body)
                    .build(),
            )
            val events = mutableListOf<ChatTurnEvent>()

            withTimeout(10_000) {
                repository()
                    .streamTurn(ChatRequest(text = "What is two plus two?"))
                    .collect { event ->
                        events += event
                        delay(2)
                    }
            }

            assertEquals(deltaCount + 1, events.size)
            assertEquals(
                (0 until deltaCount).map { "d$it" },
                events.dropLast(1).map { (it as ChatTurnEvent.Delta).text },
            )
            val done = (events.last() as ChatTurnEvent.Done).done
            assertEquals("conv-many", done.conversationId)
            assertEquals(77L, done.traceId)
        }

    @Test
    fun httpErrorMapsApiError() =
        runBlocking {
            server.enqueue(jsonResponse(502, "chat_error_502.json"))
            val failure =
                runCatching {
                    withTimeout(15_000) {
                        repository().streamTurn(ChatRequest(text = "What is two plus two?")).toList()
                    }
                }.exceptionOrNull()
            assertTrue(failure is ChatStreamException)
            val error = (failure as ChatStreamException).error
            assertEquals(ApiError.Server("Conversation model unavailable", "7"), error)
        }

    @Test
    fun streamEndingWithoutDoneIsAnError() =
        runBlocking {
            server.enqueue(
                MockResponse
                    .Builder()
                    .addHeader("Content-Type", "text/event-stream")
                    .body("event: delta\ndata: {\"text\":\"Partial\"}\n\n")
                    .build(),
            )
            val failure =
                runCatching {
                    withTimeout(15_000) {
                        repository().streamTurn(ChatRequest(text = "What is two plus two?")).toList()
                    }
                }.exceptionOrNull()
            assertTrue(failure is ChatStreamException)
            assertEquals(
                "The conversation stream ended early.",
                (failure as ChatStreamException).message,
            )
        }

    @Test
    fun chatClientRemovesReadTimeoutAndOverridesAShortBaseTimeout() {
        val base = api.okHttpClient
        assertEquals(10_000, base.readTimeoutMillis)
        val derived = chatOkHttpClient(base)
        assertEquals(0, derived.readTimeoutMillis)
        assertSame(base.cookieJar, derived.cookieJar)
        assertEquals(base.interceptors.size, derived.interceptors.size)

        val shortBase = OkHttpClient.Builder().readTimeout(25, TimeUnit.MILLISECONDS).build()
        assertEquals(25, shortBase.readTimeoutMillis)
        assertEquals(0, chatOkHttpClient(shortBase).readTimeoutMillis)
    }

    @Test
    fun delayedSseEventsAreNotCutOffByReadTimeout() =
        runBlocking {
            server.enqueue(
                MockResponse
                    .Builder()
                    .addHeader("Content-Type", "text/event-stream")
                    .body(ChatFixtures.text("chat_stream_delta_done.sse"))
                    .bodyDelay(400, TimeUnit.MILLISECONDS)
                    .build(),
            )
            val events =
                withTimeout(15_000) {
                    repository().streamTurn(ChatRequest(text = "What is two plus two?")).toList()
                }
            assertEquals(3, events.size)
            assertEquals(ChatTurnEvent.Delta("Two"), events[0])
            assertTrue(events[2] is ChatTurnEvent.Done)
        }

    @Test
    fun delayedTranscribeResponseIsNotCutOffByReadTimeout() =
        runBlocking {
            server.enqueue(
                MockResponse
                    .Builder()
                    .addHeader("Content-Type", "application/json")
                    .body(ChatFixtures.text("speech_transcribe.json"))
                    .bodyDelay(400, TimeUnit.MILLISECONDS)
                    .build(),
            )
            val outcome = repository().transcribe(WavEncoder.encode(byteArrayOf(1, 2, 3, 4)))
            assertTrue(outcome is Outcome.Ok)
            assertEquals("What is two plus two?", (outcome as Outcome.Ok).value.text)
        }

    @Test
    fun transcribeRethrowsCancellationFromApiProvider() =
        runBlocking {
            val repository = ChatRepository(apiProvider = { throw CancellationException("cancelled") })
            try {
                repository.transcribe(byteArrayOf(1, 2, 3))
                fail("Expected CancellationException")
            } catch (expected: CancellationException) {
                assertEquals("cancelled", expected.message)
            }
        }

    @Test
    fun transcribePostsWavBytesAndParsesTranscript() =
        runBlocking {
            server.enqueue(jsonResponse(200, "speech_transcribe.json"))
            val wav = WavEncoder.encode(byteArrayOf(1, 2, 3, 4))

            val outcome = repository().transcribe(wav)

            assertTrue(outcome is Outcome.Ok)
            val transcript = (outcome as Outcome.Ok).value
            assertEquals("What is two plus two?", transcript.text)
            assertEquals(412.5, transcript.ms ?: 0.0, 0.0)
            assertEquals("whisper-large", transcript.model)

            val recorded = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
            assertEquals("POST", recorded.method)
            assertEquals("/admin/api/me/speech/transcribe", recorded.url.encodedPath)
            assertEquals("audio/wav", recorded.headers["Content-Type"])
            assertEquals("application/json", recorded.headers["Accept"])
            assertTrue(checkNotNull(recorded.body).toByteArray().contentEquals(wav))
        }

    @Test
    fun speakPostsTheReplyAndReturnsItsAudio() =
        runBlocking {
            server.enqueue(
                MockResponse
                    .Builder()
                    .addHeader("Content-Type", "audio/mpeg")
                    .body("audio")
                    .build(),
            )

            val outcome = repository().speak("x".repeat(MAX_SPOKEN_CHARS + 1))

            assertEquals("audio", (outcome as Outcome.Ok).value.decodeToString())
            val recorded = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
            assertEquals("/admin/api/me/speech/speak", recorded.url.encodedPath)
            assertEquals("{\"text\":\"${"x".repeat(MAX_SPOKEN_CHARS)}\"}", checkNotNull(recorded.body).utf8())
        }

    @Test
    fun transcribeConflictMapsServerDetail() =
        runBlocking {
            server.enqueue(jsonResponse(409, "speech_error_409.json"))

            val outcome = repository().transcribe(byteArrayOf(1, 2, 3))

            assertTrue(outcome is Outcome.Err)
            val error = (outcome as Outcome.Err).error
            assertTrue(error is ApiError.Conflict)
            assertEquals("Speech is turned off in Settings.", (error as ApiError.Conflict).message)
        }
}

private object NoopCookieJar : CookieJar {
    override fun saveFromResponse(
        url: HttpUrl,
        cookies: List<Cookie>,
    ) = Unit

    override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
}
