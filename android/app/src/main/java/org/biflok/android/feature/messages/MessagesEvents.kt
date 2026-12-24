package org.biflok.android.feature.messages

import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.flow.filter
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.intOrNull
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Sse
import org.biflok.android.feature.board.debounceTrailing

sealed interface MessageEvent {
    data class Arrived(
        val conversationId: Int?,
    ) : MessageEvent

    data object Reset : MessageEvent
}

interface MessageEventSource {
    fun debouncedRefresh(conversationId: Int? = null): Flow<MessageEvent>
}

/** Parses one server SSE frame into a private-message event; other kinds are ignored. */
fun parseMessageEvent(
    kind: String?,
    rawData: String?,
): MessageEvent? =
    when (kind) {
        "reset" -> MessageEvent.Reset
        "board.message" -> {
            val root =
                rawData
                    ?.takeIf { it.isNotBlank() }
                    ?.let { runCatching { BiflokJson.parseToJsonElement(it) }.getOrNull() } as? JsonObject
            val payload = (root?.get("data") as? JsonObject) ?: root
            MessageEvent.Arrived((payload?.get("conversation_id") as? JsonPrimitive)?.intOrNull)
        }
        else -> null
    }

/**
 * Live private-message updates over the shared `/admin/api/hive/events` stream. The server sends
 * `board.message` only to the people in the conversation, so a person never hears of others'.
 */
class MessagesEvents(
    private val apiClient: ApiClient,
    private val reconnectDelayMillis: Long = 1_000L,
    private val debounceMillis: Long = 1_000L,
) : MessageEventSource {
    @Volatile
    private var lastEventId: String? = null

    @Volatile
    private var started = false

    fun events(): Flow<MessageEvent> =
        channelFlow {
            val restarted = synchronized(this@MessagesEvents) { started.also { started = true } }
            if (restarted) send(MessageEvent.Reset)
            Sse
                .flow(
                    client = apiClient.okHttpClient,
                    url = apiClient.apiUrl("hive/events"),
                    lastEventId = lastEventId,
                    reconnectDelayMillis = reconnectDelayMillis,
                ).collect { frame ->
                    if (!frame.id.isNullOrEmpty()) lastEventId = frame.id
                    parseMessageEvent(frame.event, frame.data)?.let { send(it) }
                }
        }

    override fun debouncedRefresh(conversationId: Int?): Flow<MessageEvent> =
        events()
            .filter { event ->
                when (event) {
                    MessageEvent.Reset -> true
                    is MessageEvent.Arrived ->
                        conversationId == null || event.conversationId == null || event.conversationId == conversationId
                }
            }.debounceTrailing(debounceMillis)
}
