package org.biflok.android.feature.chat

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.DelicateCoroutinesApi
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.SendChannel
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.channels.trySendBlocking
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.buffer
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.sse.EventSource
import okhttp3.sse.EventSourceListener
import okhttp3.sse.EventSources
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.Headers
import retrofit2.http.POST
import retrofit2.http.Query
import java.io.IOException
import java.util.concurrent.TimeUnit

interface ChatGateway {
    fun streamTurn(request: ChatRequest): Flow<ChatTurnEvent>

    suspend fun transcribe(wav: ByteArray): Outcome<SpeechTranscript>

    /** [text] read aloud in the household's voice, as an audio file. */
    suspend fun speak(text: String): Outcome<ByteArray>

    /** The person's own thread since [since] (ISO 8601), recognised voice turns included. */
    suspend fun history(since: String?): Outcome<ServerChatThread> = Outcome.Ok(ServerChatThread())
}

sealed interface ChatTurnEvent {
    data class Delta(
        val text: String,
        val phase: String? = null,
    ) : ChatTurnEvent

    data class Done(
        val done: ChatDone,
    ) : ChatTurnEvent

    data class Error(
        val message: String,
        val traceId: Long? = null,
    ) : ChatTurnEvent
}

class ChatStreamException(
    val error: ApiError,
    cause: Throwable? = null,
) : Exception(error.displayMessage, cause)

interface ChatHistoryApi {
    @GET("me/chat/history")
    suspend fun history(
        @Query("since") since: String?,
        @Query("limit") limit: Int = HISTORY_PAGE,
    ): ServerChatThread

    companion object {
        const val HISTORY_PAGE = 200
    }
}

interface ChatSpeechApi {
    @Headers("Accept: application/json")
    @POST("me/speech/transcribe")
    suspend fun transcribe(
        @Body audio: okhttp3.RequestBody,
    ): SpeechTranscript

    @POST("me/speech/speak")
    suspend fun speak(
        @Body say: SpeechRequest,
    ): okhttp3.ResponseBody
}

@OptIn(DelicateCoroutinesApi::class)
private fun SendChannel<ChatTurnEvent>.deliver(event: ChatTurnEvent): Boolean = trySendBlocking(event).isSuccess

/** Derives a client with no read timeout for long-running chat streams and speech uploads. */
internal fun chatOkHttpClient(base: OkHttpClient): OkHttpClient =
    base
        .newBuilder()
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

/** Streams one `/me/chat` SSE turn and uploads speech recordings to `/me/speech/transcribe`. */
class ChatRepository(
    private val apiProvider: suspend () -> ApiClient,
) : ChatGateway {
    override fun streamTurn(request: ChatRequest): Flow<ChatTurnEvent> =
        callbackFlow {
            val api = apiProvider()
            val encoded = BiflokJson.encodeToString(ChatRequest.serializer(), request)
            val payload = encoded.toRequestBody(JSON_MEDIA_TYPE)
            val httpRequest =
                Request
                    .Builder()
                    .url(api.apiUrl("me/chat"))
                    .header("Accept", "text/event-stream")
                    .header("Content-Type", "application/json")
                    .post(payload)
                    .build()
            var completed = false
            val listener =
                object : EventSourceListener() {
                    override fun onOpen(
                        eventSource: EventSource,
                        response: Response,
                    ) {
                        if (!response.isSuccessful || !isEventStream(response)) {
                            val error = responseError(response)
                            if (!isClosedForSend) close(ChatStreamException(error))
                        }
                    }

                    override fun onEvent(
                        eventSource: EventSource,
                        id: String?,
                        type: String?,
                        data: String,
                    ) {
                        val parsed =
                            runCatching {
                                BiflokJson.decodeFromString(ChatEventData.serializer(), data)
                            }.getOrNull()
                        if (parsed == null) {
                            if (!isClosedForSend) {
                                close(ChatStreamException(ApiError.Server(ApiError.FALLBACK_MESSAGE)))
                            }
                            return
                        }
                        when (type) {
                            "delta" -> {
                                val text = parsed.text
                                if (text != null && !isClosedForSend) {
                                    if (!deliver(ChatTurnEvent.Delta(text = text, phase = parsed.phase))) return
                                }
                            }
                            "done" -> {
                                completed = true
                                val done =
                                    ChatDone(
                                        turnId = parsed.turnId,
                                        conversationId = parsed.conversationId,
                                        traceId = parsed.traceId,
                                        silent = parsed.silent == true,
                                        continueConversation = parsed.continueConversation,
                                    )
                                if (!isClosedForSend) {
                                    val delivered = deliver(ChatTurnEvent.Done(done))
                                    close(
                                        if (delivered) {
                                            null
                                        } else {
                                            ChatStreamException(ApiError.Server(STREAM_ENDED_EARLY))
                                        },
                                    )
                                }
                            }
                            "error" -> {
                                completed = true
                                val message =
                                    parsed.message?.takeIf { it.isNotBlank() }
                                        ?: DEFAULT_CONVERSATION_ERROR
                                if (!isClosedForSend) {
                                    val delivered =
                                        deliver(
                                            ChatTurnEvent.Error(message = message, traceId = parsed.traceId),
                                        )
                                    close(
                                        if (delivered) {
                                            null
                                        } else {
                                            ChatStreamException(ApiError.Server(message))
                                        },
                                    )
                                }
                            }
                        }
                    }

                    override fun onClosed(eventSource: EventSource) {
                        if (!completed && !isClosedForSend) {
                            close(
                                ChatStreamException(
                                    ApiError.Server(STREAM_ENDED_EARLY),
                                ),
                            )
                        }
                    }

                    override fun onFailure(
                        eventSource: EventSource,
                        t: Throwable?,
                        response: Response?,
                    ) {
                        if (isClosedForSend) return
                        val error =
                            when {
                                response != null -> responseError(response)
                                t is IOException -> ApiError.Offline
                                else ->
                                    ApiError.Server(
                                        t?.message?.takeIf { it.isNotBlank() }
                                            ?: ApiError.FALLBACK_MESSAGE,
                                    )
                            }
                        close(ChatStreamException(error, t))
                    }
                }
            val httpClient = chatOkHttpClient(api.okHttpClient)
            val source = EventSources.createFactory(httpClient).newEventSource(httpRequest, listener)
            awaitClose { source.cancel() }
        }.buffer(Channel.UNLIMITED)

    override suspend fun transcribe(wav: ByteArray): Outcome<SpeechTranscript> {
        val audio = wav.toRequestBody(WAV_MEDIA_TYPE)
        return speech { it.transcribe(audio) }
    }

    override suspend fun speak(text: String): Outcome<ByteArray> =
        speech { api ->
            val body = api.speak(SpeechRequest(text.take(MAX_SPOKEN_CHARS)))
            withContext(Dispatchers.IO) { body.bytes() }
        }

    private suspend fun <T> speech(call: suspend (ChatSpeechApi) -> T): Outcome<T> {
        val api =
            try {
                apiProvider()
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                return Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
            }
        val httpClient = chatOkHttpClient(api.okHttpClient)
        val speechApi =
            api
                .retrofit
                .newBuilder()
                .client(httpClient)
                .build()
                .create(ChatSpeechApi::class.java)
        return api.outcome { call(speechApi) }
    }

    override suspend fun history(since: String?): Outcome<ServerChatThread> {
        val api =
            try {
                apiProvider()
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                return Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
            }
        val historyApi = api.retrofit.create(ChatHistoryApi::class.java)
        return api.outcome { historyApi.history(since) }
    }

    private fun isEventStream(response: Response): Boolean =
        response
            .header("Content-Type")
            .orEmpty()
            .substringBefore(';')
            .trim()
            .equals(EVENT_STREAM_MEDIA_TYPE, ignoreCase = true)

    private fun responseError(response: Response): ApiError {
        val body =
            runCatching {
                response.peekBody(MAX_ERROR_BODY_BYTES).string()
            }.getOrNull()
        if (!response.isSuccessful) return ApiError.fromHttp(response.code, body)
        return ApiError.Server(ApiError.FALLBACK_MESSAGE)
    }

    companion object {
        private const val EVENT_STREAM_MEDIA_TYPE = "text/event-stream"
        private const val DEFAULT_CONVERSATION_ERROR = "Conversation unavailable."
        private const val STREAM_ENDED_EARLY = "The conversation stream ended early."
        private const val MAX_ERROR_BODY_BYTES = 1024L * 1024L
        private val JSON_MEDIA_TYPE = "application/json".toMediaType()
        private val WAV_MEDIA_TYPE = "audio/wav".toMediaType()
    }
}
