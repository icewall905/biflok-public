package org.biflok.android.feature.desktop

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject

// Hand copy of server/biflok/desktop/remote_protocol.py (android-app-plan/02 §A). The fixtures in
// desktop/protocol-fixtures/remote/{phone,server}/ are the contract; RemoteMessagesTest parses
// and round-trips every one of them.

/** Protocol version the phone speaks (`PROTOCOL_VERSION` in protocol.py). */
const val REMOTE_PROTOCOL_VERSION = 1

/** Longest turn or answer text the server accepts (`REMOTE_TURN_TEXT_MAX_LENGTH`). */
const val REMOTE_TURN_TEXT_MAX_LENGTH = 4000

/** Snapshots are rate limited to one per this many milliseconds per session. */
const val SNAPSHOT_MIN_INTERVAL_MILLIS = 1_000L

/** While the PC screen is on show, the phone asks for a fresh frame this often. */
const val LIVE_FRAME_INTERVAL_MILLIS = 1_000L

/** Close codes of the phone socket. */
object RemoteCloseCodes {
    const val NORMAL = 1000
    const val TRY_AGAIN_LATER = 1013
    const val UNAUTHENTICATED = 4401
    const val NO_PERSON = 4403
    const val DISABLED = 4423
}

/** `error.code` values the phone socket sends. */
object RemoteErrorCodes {
    const val NOT_ATTACHED = "not_attached"
    const val NOT_CONTROLLABLE = "not_controllable"
    const val BUSY = "busy"
    const val OFFLINE = "offline"
    const val DISABLED = "disabled"
    const val RATE_LIMITED = "rate_limited"
    const val BAD_REQUEST = "bad_request"
    const val TIMEOUT = "timeout"
}

// -- Phone → server -----------------------------------------------------------------------------

@Serializable
sealed interface PhoneMessage

@Serializable
@SerialName("hello")
data class PhoneHello(
    val client: String,
    val version: String,
    val protocol: Int = REMOTE_PROTOCOL_VERSION,
) : PhoneMessage

@Serializable
@SerialName("attach")
data class PhoneAttach(
    val session: String,
) : PhoneMessage

@Serializable
@SerialName("detach")
data object PhoneDetach : PhoneMessage

@Serializable
@SerialName("turn")
data class PhoneTurn(
    val id: String,
    val text: String,
    @SerialName("allow_actions") val allowActions: Boolean = false,
    val speak: Boolean = false,
) : PhoneMessage

@Serializable
@SerialName("cancel")
data class PhoneCancel(
    val re: String,
) : PhoneMessage

@Serializable
@SerialName("confirm")
data class PhoneConfirm(
    val re: String,
    val ok: Boolean,
) : PhoneMessage

@Serializable
@SerialName("answer")
data class PhoneAnswer(
    val re: String,
    val text: String,
) : PhoneMessage

@Serializable
@SerialName("snapshot")
data class PhoneSnapshot(
    val id: String,
) : PhoneMessage

@Serializable
@SerialName("watch")
data class PhoneWatch(
    val on: Boolean,
) : PhoneMessage

@Serializable
@SerialName("ping")
data object PhonePing : PhoneMessage

// -- Server → phone -----------------------------------------------------------------------------

/** One live Desktop Bee session as a phone sees it (`SessionItem`). */
@Serializable
data class SessionItem(
    val id: String,
    val person: String,
    @SerialName("person_name") val personName: String,
    val platform: String,
    @SerialName("client_version") val clientVersion: String,
    @SerialName("started_at") val startedAt: String,
    /** idle | watching | asking | driving */
    val mode: String = "idle",
    @SerialName("remote_allowed") val remoteAllowed: Boolean = false,
    val controllable: Boolean = false,
    val busy: Boolean = false,
    @SerialName("active_app") val activeApp: String? = null,
    /** What the owner calls that computer; null from an older Desktop Bee. */
    @SerialName("device_name") val deviceName: String? = null,
)

@Serializable
data class RemoteHistoryEntry(
    /** user | assistant */
    val role: String,
    val text: String,
    val at: String,
)

/** REST `GET /admin/api/desktop/live`. */
@Serializable
data class LiveSessions(
    val items: List<SessionItem> = emptyList(),
)

@Serializable
sealed interface ServerMessage

@Serializable
@SerialName("welcome")
data class ServerWelcome(
    val person: String,
    val role: String,
    @SerialName("remote_enabled") val remoteEnabled: Boolean = true,
) : ServerMessage

@Serializable
@SerialName("sessions")
data class ServerSessions(
    val items: List<SessionItem> = emptyList(),
) : ServerMessage

@Serializable
@SerialName("attached")
data class ServerAttached(
    val session: String,
    val state: SessionItem,
    val history: List<RemoteHistoryEntry> = emptyList(),
) : ServerMessage

@Serializable
@SerialName("session.state")
data class ServerSessionState(
    val session: String,
    val state: SessionItem,
) : ServerMessage

@Serializable
@SerialName("session.ended")
data class ServerSessionEnded(
    val session: String,
    val reason: String = "",
) : ServerMessage

@Serializable
@SerialName("turn.started")
data class ServerTurnStarted(
    val id: String,
    /** phone | desktop */
    val origin: String = "desktop",
    val text: String = "",
) : ServerMessage

@Serializable
@SerialName("turn.status")
data class ServerTurnStatus(
    val re: String,
    /** thinking | acting | waiting_user */
    val state: String,
    val step: Int = 0,
) : ServerMessage

@Serializable
@SerialName("turn.delta")
data class ServerTurnDelta(
    val re: String,
    val text: String,
) : ServerMessage

@Serializable
@SerialName("action")
data class ServerAction(
    val id: String,
    val re: String,
    val tool: String,
    val args: JsonObject = JsonObject(emptyMap()),
    val why: String? = null,
    @SerialName("needs_confirmation") val needsConfirmation: Boolean = false,
    /** requested | done | failed | declined */
    val state: String = "requested",
    val error: String? = null,
) : ServerMessage

@Serializable
@SerialName("confirm.request")
data class ServerConfirmRequest(
    val id: String,
    val re: String? = null,
    val text: String,
    /** irreversible | local_rule | step_limit */
    val reason: String = "irreversible",
) : ServerMessage

@Serializable
@SerialName("confirm.resolved")
data class ServerConfirmResolved(
    val re: String,
    val ok: Boolean,
    /** desktop | phone | timeout */
    val by: String,
) : ServerMessage

@Serializable
@SerialName("ask.request")
data class ServerAskRequest(
    val id: String,
    val re: String? = null,
    val question: String,
) : ServerMessage

@Serializable
@SerialName("ask.resolved")
data class ServerAskResolved(
    val re: String,
    val by: String,
) : ServerMessage

/** One screen image; `private` means the PC withheld it and [data] is null. Never logged. */
@Serializable
@SerialName("frame")
data class ServerFrame(
    val re: String,
    val at: String,
    val data: String? = null,
    val private: Boolean = false,
) : ServerMessage {
    override fun toString(): String = "ServerFrame(re=$re, at=$at, private=$private, data=${if (data == null) "null" else "<redacted>"})"
}

@Serializable
@SerialName("turn.reply")
data class ServerTurnReply(
    val re: String,
    val text: String = "",
    val stopped: String? = null,
    val steps: Int = 0,
) : ServerMessage

@Serializable
@SerialName("error")
data class ServerError(
    val re: String? = null,
    val code: String,
    val message: String = "",
    @SerialName("retry_after") val retryAfter: Double? = null,
) : ServerMessage

@Serializable
@SerialName("pong")
data object ServerPong : ServerMessage

/** A message type this app does not know yet; ignored by the reducer instead of crashing. */
data class ServerUnknown(
    val type: String,
) : ServerMessage

/** JSON for the remote socket: `type` discriminator, every field written so fixtures round-trip. */
val RemoteJson: Json =
    Json {
        classDiscriminator = "type"
        encodeDefaults = true
        explicitNulls = true
        // Additive server fields on known messages must not break an older phone.
        ignoreUnknownKeys = true
    }

/** Known server → phone `type` values (`SERVER_TO_PHONE_TYPES`). */
val SERVER_TO_PHONE_TYPES: Set<String> =
    setOf(
        "welcome",
        "sessions",
        "attached",
        "session.state",
        "session.ended",
        "turn.started",
        "turn.status",
        "turn.delta",
        "action",
        "confirm.request",
        "confirm.resolved",
        "ask.request",
        "ask.resolved",
        "frame",
        "turn.reply",
        "error",
        "pong",
    )

/** Known phone → server `type` values (`PHONE_MESSAGE_TYPES`). */
val PHONE_MESSAGE_TYPES: Set<String> =
    setOf("hello", "attach", "detach", "turn", "cancel", "confirm", "answer", "snapshot", "watch", "ping")

fun encodePhoneMessage(message: PhoneMessage): String = RemoteJson.encodeToString(PhoneMessage.serializer(), message)

fun decodePhoneMessage(text: String): PhoneMessage = RemoteJson.decodeFromString(PhoneMessage.serializer(), text)

fun encodeServerMessage(message: ServerMessage): String {
    require(message !is ServerUnknown) { "Unknown messages cannot be encoded" }
    return RemoteJson.encodeToString(ServerMessage.serializer(), message)
}

/**
 * Decodes one server message. An unknown `type` becomes [ServerUnknown]; malformed JSON or a
 * known type with a bad shape returns null. Never throws, so a newer server cannot crash the app.
 */
fun decodeServerMessage(text: String): ServerMessage? =
    try {
        val element = RemoteJson.parseToJsonElement(text).jsonObject
        val type = (element["type"] as? JsonPrimitive)?.contentOrNull
        when {
            type == null -> null
            type !in SERVER_TO_PHONE_TYPES -> ServerUnknown(type)
            else -> RemoteJson.decodeFromJsonElement(ServerMessage.serializer(), element)
        }
    } catch (_: SerializationException) {
        null
    } catch (_: IllegalArgumentException) {
        null
    }

/** Parses the REST live-sessions list. */
fun decodeLiveSessions(text: String): LiveSessions = RemoteJson.decodeFromString(LiveSessions.serializer(), text)
