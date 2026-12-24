package org.biflok.android.feature.health

import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.buffer
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.MultipartBody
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
import java.io.IOException
import java.util.concurrent.TimeUnit

sealed interface HealthChatEvent {
    data class Delta(
        val text: String,
        val phase: String? = null,
    ) : HealthChatEvent

    data class Done(
        val traceId: Long? = null,
        val silent: Boolean = false,
    ) : HealthChatEvent

    data class Error(
        val message: String,
    ) : HealthChatEvent
}

class HealthStreamException(
    val error: ApiError,
) : Exception(error.displayMessage)

/** Console health routes under `/admin/api/health`; auth rides the shared session cookie. */
class HealthRepository(
    private val apiClient: ApiClient,
) {
    private val api: HealthApi by lazy { apiClient.create(HealthApi::class.java) }

    suspend fun overview(): Outcome<HealthOverviewDto> = apiClient.outcome { api.overview() }

    suspend fun profile(): Outcome<JsonObject> = apiClient.outcome { api.profile() }

    suspend fun updateProfile(body: JsonObject): Outcome<JsonObject> = apiClient.outcome { api.updateProfile(body) }

    suspend fun routines(): Outcome<List<HealthRoutineDto>> = apiClient.outcome { api.routines() }

    suspend fun updateRoutine(
        routine: String,
        body: HealthRoutineUpdateRequest,
    ): Outcome<HealthRoutineDto> = apiClient.outcome { api.updateRoutine(routine, body) }

    suspend fun runRoutine(
        routine: String,
        dryRun: Boolean = false,
    ): Outcome<JsonObject> = apiClient.outcome { api.runRoutine(routine, JsonObject(mapOf("dry_run" to JsonPrimitive(dryRun)))) }

    suspend fun testConnections(): Outcome<Map<String, JsonObject>> = apiClient.outcome { api.testConnections() }

    suspend fun activity(
        cursor: String? = null,
        limit: Int = 20,
    ): Outcome<HealthActivityDto> = apiClient.outcome { api.activity(cursor, limit.coerceIn(1, 100)) }

    suspend fun memory(): Outcome<JsonObject> = apiClient.outcome { api.memory() }

    suspend fun deleteMemory(key: String): Outcome<JsonObject> = apiClient.outcome { api.deleteMemory(key) }

    suspend fun principles(): Outcome<JsonObject> = apiClient.outcome { api.principles() }

    suspend fun createPrinciple(body: JsonObject): Outcome<JsonObject> = apiClient.outcome { api.createPrinciple(body) }

    suspend fun putActivePrinciples(items: List<JsonObject>): Outcome<List<JsonObject>> =
        apiClient.outcome { api.putActivePrinciples(items) }

    suspend fun updatePrinciple(
        id: String,
        body: JsonObject,
    ): Outcome<JsonObject> = apiClient.outcome { api.updatePrinciple(id, body) }

    suspend fun deletePrinciple(id: String): Outcome<JsonObject> = apiClient.outcome { api.deletePrinciple(id) }

    suspend fun duplicatePrinciple(id: String): Outcome<JsonObject> = apiClient.outcome { api.duplicatePrinciple(id) }

    suspend fun draftPrinciple(documentId: Long): Outcome<JsonObject> =
        apiClient.outcome { api.draftPrinciple(JsonObject(mapOf("document_id" to JsonPrimitive(documentId)))) }

    suspend fun facts(): Outcome<List<HealthFactDto>> = apiClient.outcome { api.facts() }

    suspend fun createFact(body: JsonObject): Outcome<HealthFactDto> = apiClient.outcome { api.createFact(body) }

    suspend fun updateFact(
        id: Long,
        body: JsonObject,
    ): Outcome<HealthFactDto> = apiClient.outcome { api.updateFact(id, body) }

    suspend fun deleteFact(id: Long): Outcome<JsonObject> = apiClient.outcome { api.deleteFact(id) }

    suspend fun confirmFact(id: Long): Outcome<HealthFactDto> = apiClient.outcome { api.confirmFact(id) }

    suspend fun goals(): Outcome<List<HealthGoalDto>> = apiClient.outcome { api.goals() }

    suspend fun createGoal(body: JsonObject): Outcome<HealthGoalDto> = apiClient.outcome { api.createGoal(body) }

    suspend fun updateGoal(
        id: Long,
        body: JsonObject,
    ): Outcome<HealthGoalDto> = apiClient.outcome { api.updateGoal(id, body) }

    suspend fun deleteGoal(id: Long): Outcome<JsonObject> = apiClient.outcome { api.deleteGoal(id) }

    suspend fun documents(): Outcome<List<JsonObject>> = apiClient.outcome { api.documents() }

    suspend fun uploadDocument(
        fileName: String,
        mime: String,
        bytes: ByteArray,
        title: String,
        visibility: String = "private",
    ): Outcome<JsonObject> =
        apiClient.outcome {
            val file = MultipartBody.Part.createFormData("file", fileName, bytes.toRequestBody(mime.toMediaTypeOrNull()))
            api.uploadDocument(file, title.toRequestBody(TEXT_PLAIN), visibility.toRequestBody(TEXT_PLAIN))
        }

    suspend fun deleteDocument(id: Long): Outcome<JsonObject> = apiClient.outcome { api.deleteDocument(id) }

    suspend fun submitEntry(
        kind: String,
        fields: Map<String, String>,
        idempotencyKey: String? = null,
    ): Outcome<JsonObject> = apiClient.outcome { api.submitEntry(kind, idempotencyKey, fields) }

    /** SSE stream of `POST /admin/api/health/chat` (`delta`/`done`/`error` events, 06 §6.6). */
    fun streamChat(
        text: String,
        images: List<String> = emptyList(),
    ): Flow<HealthChatEvent> =
        callbackFlow {
            val client =
                apiClient.okHttpClient
                    .newBuilder()
                    .readTimeout(0, TimeUnit.MILLISECONDS)
                    .build()
            val payload = BiflokJson.encodeToString(HealthChatRequest.serializer(), HealthChatRequest(text, images))
            val request =
                Request
                    .Builder()
                    .url(apiClient.apiUrl("health/chat"))
                    .header("Accept", "text/event-stream")
                    .header("Content-Type", "application/json")
                    .post(payload.toRequestBody(JSON_MEDIA_TYPE))
                    .build()
            var completed = false
            val listener =
                object : EventSourceListener() {
                    override fun onOpen(
                        eventSource: EventSource,
                        response: Response,
                    ) {
                        val stream = response.header("Content-Type").orEmpty().startsWith("text/event-stream", true)
                        if (!response.isSuccessful || !stream) {
                            if (!isClosedForSend) close(HealthStreamException(responseError(response)))
                        }
                    }

                    override fun onEvent(
                        eventSource: EventSource,
                        id: String?,
                        type: String?,
                        data: String,
                    ) {
                        if (type != "delta" && type != "done" && type != "error") return
                        val event = runCatching { BiflokJson.decodeFromString(HealthChatEventData.serializer(), data) }.getOrNull()
                        if (event == null) {
                            if (!isClosedForSend) close(HealthStreamException(ApiError.Server(ApiError.FALLBACK_MESSAGE)))
                            return
                        }
                        if (isClosedForSend) return
                        when (type) {
                            "delta" -> event.text?.let { trySend(HealthChatEvent.Delta(it, event.phase)) }
                            "done" -> {
                                completed = true
                                trySend(HealthChatEvent.Done(event.traceId, event.silent == true))
                                close()
                            }
                            else -> {
                                completed = true
                                val message = event.message?.takeIf { it.isNotBlank() } ?: "Hale could not answer just now."
                                trySend(HealthChatEvent.Error(message))
                                close()
                            }
                        }
                    }

                    override fun onClosed(eventSource: EventSource) {
                        if (!completed && !isClosedForSend) close(HealthStreamException(ApiError.Server(STREAM_ENDED_EARLY)))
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
                                else -> ApiError.Server(t?.message?.takeIf { it.isNotBlank() } ?: ApiError.FALLBACK_MESSAGE)
                            }
                        close(HealthStreamException(error))
                    }
                }
            val source = EventSources.createFactory(client).newEventSource(request, listener)
            awaitClose { source.cancel() }
        }.buffer(Channel.UNLIMITED)

    private fun responseError(response: Response): ApiError {
        val body = runCatching { response.peekBody(1024L * 1024L).string() }.getOrNull()
        return if (!response.isSuccessful) ApiError.fromHttp(response.code, body) else ApiError.Server(ApiError.FALLBACK_MESSAGE)
    }

    companion object {
        private const val STREAM_ENDED_EARLY = "The chat stream ended early."
        private val JSON_MEDIA_TYPE = "application/json".toMediaType()
        private val TEXT_PLAIN = "text/plain".toMediaType()
    }
}
