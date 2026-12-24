package org.biflok.android.feature.chat

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

const val MAX_CHAT_PHOTOS = 4
const val MAX_CHAT_COMPOSER_CHARS = 8192
const val MAX_HISTORY_MESSAGES = 40
const val MAX_HISTORY_CHARS = 2048

/** The longest text the server reads aloud (`speech_api.MAX_CHARS`). */
const val MAX_SPOKEN_CHARS = 2000
const val DEFAULT_PICTURE_PROMPT = "What is in this picture?"

@Serializable
data class ChatHistoryMessage(
    val role: String,
    val content: String,
)

/** Body of `POST /admin/api/me/chat`; mirrors `me_api.ChatMessage`. */
@Serializable
data class ChatRequest(
    val text: String,
    @SerialName("conversation_id") val conversationId: String? = null,
    val history: List<ChatHistoryMessage> = emptyList(),
    val images: List<String> = emptyList(),
)

/** `data:` payload of one streamed SSE event from `/me/chat`. */
@Serializable
data class ChatEventData(
    val text: String? = null,
    val phase: String? = null,
    val message: String? = null,
    @SerialName("silent") val silent: Boolean? = null,
    @SerialName("trace_id") val traceId: Long? = null,
    @SerialName("turn_id") val turnId: String? = null,
    @SerialName("conversation_id") val conversationId: String? = null,
    @SerialName("continue_conversation") val continueConversation: Boolean? = null,
)

data class ChatDone(
    val turnId: String? = null,
    val conversationId: String? = null,
    val traceId: Long? = null,
    val silent: Boolean = false,
    val continueConversation: Boolean? = null,
)

/** One message of the person's own thread, as `GET /me/chat/history` returns it. */
@Serializable
data class ServerChatMessage(
    val id: String,
    val turn: Long,
    val at: String,
    val channel: String,
    val role: String,
    val content: String,
)

/** Body of `GET /admin/api/me/chat/history`; mirrors `chat_history.recent`. */
@Serializable
data class ServerChatThread(
    val messages: List<ServerChatMessage> = emptyList(),
    @SerialName("next_before") val nextBefore: Long? = null,
)

@Serializable
data class SpeechTranscript(
    val text: String = "",
    val ms: Double? = null,
    val model: String? = null,
)

/** Body of `POST /admin/api/me/speech/speak`; mirrors `speech_api.Say`. */
@Serializable
data class SpeechRequest(
    val text: String,
)

enum class ChatRole {
    User,
    Assistant,
}

/**
 * A message shown in the thread. Messages typed here are persisted in the Room chat cache;
 * a recognised voice turn read back from the server has a negative id and its [channel].
 */
data class ChatMessage(
    val id: Long,
    val role: ChatRole,
    val content: String,
    val images: List<String> = emptyList(),
    val traceId: Long? = null,
    val sentAt: Long? = null,
    val channel: String? = null,
)

data class ChatUiState(
    val loading: Boolean = true,
    val threadId: String? = null,
    /** Persisted conversation id sent back to the server on later turns. */
    val conversationId: String? = null,
    val messages: List<ChatMessage> = emptyList(),
    val composerText: String = "",
    val pendingImages: List<String> = emptyList(),
    val streaming: Boolean = false,
    val progressUpdates: List<String> = emptyList(),
    val error: String? = null,
    val canRetry: Boolean = false,
    val silentNote: Boolean = false,
    val photoBusy: Boolean = false,
    val photoError: String? = null,
    val recording: Boolean = false,
    val transcribing: Boolean = false,
    val micError: String? = null,
    /** A reply is being read aloud, or about to be. */
    val speaking: Boolean = false,
)
