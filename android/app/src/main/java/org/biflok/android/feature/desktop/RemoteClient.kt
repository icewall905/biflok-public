package org.biflok.android.feature.desktop

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.HttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.UUID

/**
 * The phone's `/admin/api/desktop/remote` socket (02 §A). The session cookie rides on the upgrade
 * request through the shared [OkHttpClient]'s cookie jar.
 *
 * - On open: `hello`; on `welcome` the backoff resets and the remembered session is re-attached.
 * - Drops reconnect after 1, 2, 5, 10, 30 s (then every 30 s); 4401/4403/4423/1013 are final.
 * - `ping` every 30 s while open (the server closes after 120 s of silence).
 * - Every server message goes through [reduceRemote]; [state] is the screen's source of truth.
 *
 * Frames are kept only as the latest one in [state]; nothing here logs or stores them.
 */
class RemoteClient(
    private val okHttpClient: OkHttpClient,
    private val socketUrl: HttpUrl,
    private val scope: CoroutineScope,
    private val clientVersion: String,
    private val backoffMillis: List<Long> = DEFAULT_BACKOFF_MILLIS,
    private val pingIntervalMillis: Long = PING_INTERVAL_MILLIS,
    private val newId: () -> String = { UUID.randomUUID().toString() },
) : RemoteLink {
    private sealed interface SocketEvent {
        data object Open : SocketEvent

        data class Text(
            val text: String,
        ) : SocketEvent

        data class Closed(
            val code: Int,
            val reason: String,
        ) : SocketEvent

        data object Failed : SocketEvent
    }

    private val _state = MutableStateFlow(RemoteState())
    override val state: StateFlow<RemoteState> = _state.asStateFlow()

    private val lock = Any()
    private var loopJob: Job? = null

    @Volatile private var socket: WebSocket? = null

    @Volatile private var open = false

    private var holders = 0

    /** Starts the socket if it is not running. Safe to call repeatedly. */
    override fun connect() {
        synchronized(lock) {
            if (loopJob?.isActive == true) return
            _state.update { reduceConnection(it, RemoteConnection.Connecting) }
            loopJob = scope.launch { runLoop() }
        }
    }

    /** Screen or service starts using the socket. */
    override fun acquire() {
        synchronized(lock) { holders += 1 }
        connect()
    }

    /** Screen or service stops using it; the last one out closes the socket and drops the frame. */
    override fun release() {
        val last =
            synchronized(lock) {
                holders = (holders - 1).coerceAtLeast(0)
                holders == 0
            }
        if (last) close()
    }

    /** Closes the socket for good and forgets the frame (memory only, gone when leaving). */
    fun close() {
        val job =
            synchronized(lock) {
                loopJob.also { loopJob = null }
            }
        job?.cancel()
        socket?.close(RemoteCloseCodes.NORMAL, null)
        socket = null
        open = false
        _state.update {
            reduceConnection(it, RemoteConnection.Closed(RemoteCloseCodes.NORMAL, "closed"))
                .copy(frame = null, attachedSessionId = null, attached = false)
        }
    }

    /** Remembers [session] and attaches now if the socket is open; re-attached after reconnects. */
    override fun attach(session: String) {
        _state.update {
            if (it.attachedSessionId == session) {
                it
            } else {
                it.copy(
                    attachedSessionId = session,
                    attached = false,
                    session = it.sessions.firstOrNull { item -> item.id == session },
                    log = emptyList(),
                    turn = null,
                    confirm = null,
                    ask = null,
                    frame = null,
                    endedReason = null,
                )
            }
        }
        send(PhoneAttach(session))
    }

    override fun detach() {
        _state.update { it.copy(attachedSessionId = null, attached = false, frame = null) }
        send(PhoneDetach)
    }

    /** Sends a phone turn; returns its id, or null when the socket is not open. */
    override fun sendTurn(
        text: String,
        allowActions: Boolean,
        speak: Boolean,
    ): String? {
        val trimmed = text.trim().take(REMOTE_TURN_TEXT_MAX_LENGTH)
        if (trimmed.isEmpty()) return null
        val id = newId()
        if (!send(PhoneTurn(id = id, text = trimmed, allowActions = allowActions, speak = speak))) return null
        _state.update { reduceLocalTurn(it, id, trimmed) }
        return id
    }

    /** STOP: sent immediately, no confirmation. */
    override fun cancel(turnId: String): Boolean = send(PhoneCancel(re = turnId))

    override fun confirm(
        actionId: String,
        ok: Boolean,
    ): Boolean {
        val sent = send(PhoneConfirm(re = actionId, ok = ok))
        if (sent) _state.update { reduceLocalConfirm(it, actionId) }
        return sent
    }

    override fun answer(
        actionId: String,
        text: String,
    ): Boolean {
        val trimmed = text.trim().take(REMOTE_TURN_TEXT_MAX_LENGTH)
        val sent = send(PhoneAnswer(re = actionId, text = trimmed))
        if (sent) _state.update { reduceLocalAnswer(it, actionId, trimmed) }
        return sent
    }

    /** Asks for one fresh frame; returns its id, or null when the socket is not open. */
    override fun snapshot(): String? {
        val id = newId()
        if (!send(PhoneSnapshot(id = id))) return null
        _state.update { reduceLocalSnapshot(it, id) }
        return id
    }

    override fun watch(on: Boolean): Boolean = send(PhoneWatch(on = on))

    fun ping(): Boolean = send(PhonePing)

    override fun clearFrame() {
        _state.update { it.copy(frame = null, pendingSnapshotId = null) }
    }

    private fun send(message: PhoneMessage): Boolean {
        val current = socket ?: return false
        if (!open) return false
        return current.send(encodePhoneMessage(message))
    }

    private suspend fun runLoop() {
        var attempt = 0
        while (currentCoroutineContext().isActive) {
            val close = connectOnce { attempt = 0 }
            open = false
            socket = null
            currentCoroutineContext().ensureActive()
            if (close != null && close.code in FINAL_CLOSE_CODES) {
                _state.update { reduceConnection(it, RemoteConnection.Closed(close.code, closeReasonText(close.code))) }
                return
            }
            val wait = backoffMillis[attempt.coerceAtMost(backoffMillis.lastIndex)]
            attempt += 1
            _state.update { reduceConnection(it, RemoteConnection.Reconnecting(attempt, wait)) }
            delay(wait)
            currentCoroutineContext().ensureActive()
            _state.update { reduceConnection(it, RemoteConnection.Connecting) }
        }
    }

    /** Runs one socket until it closes; returns the close frame, or null after a failure. */
    private suspend fun connectOnce(onWelcome: () -> Unit): SocketEvent.Closed? {
        val events = Channel<SocketEvent>(Channel.UNLIMITED)
        val listener =
            object : WebSocketListener() {
                override fun onOpen(
                    webSocket: WebSocket,
                    response: Response,
                ) {
                    events.trySend(SocketEvent.Open)
                }

                override fun onMessage(
                    webSocket: WebSocket,
                    text: String,
                ) {
                    events.trySend(SocketEvent.Text(text))
                }

                override fun onClosing(
                    webSocket: WebSocket,
                    code: Int,
                    reason: String,
                ) {
                    webSocket.close(code.takeIf { it in 1000..4999 && it != 1005 && it != 1006 } ?: 1000, null)
                    events.trySend(SocketEvent.Closed(code, reason))
                }

                override fun onClosed(
                    webSocket: WebSocket,
                    code: Int,
                    reason: String,
                ) {
                    events.trySend(SocketEvent.Closed(code, reason))
                }

                override fun onFailure(
                    webSocket: WebSocket,
                    t: Throwable,
                    response: Response?,
                ) {
                    // A refused upgrade (before the socket opens) maps to the matching close code.
                    when (response?.code) {
                        401 -> events.trySend(SocketEvent.Closed(RemoteCloseCodes.UNAUTHENTICATED, ""))
                        403 -> events.trySend(SocketEvent.Closed(RemoteCloseCodes.NO_PERSON, ""))
                        else -> events.trySend(SocketEvent.Failed)
                    }
                }
            }
        val request = Request.Builder().url(socketUrl).build()
        val webSocket = okHttpClient.newWebSocket(request, listener)
        socket = webSocket
        var pingJob: Job? = null
        try {
            for (event in events) {
                when (event) {
                    SocketEvent.Open -> {
                        open = true
                        _state.update { reduceConnection(it, RemoteConnection.Connected) }
                        webSocket.send(encodePhoneMessage(PhoneHello(client = CLIENT_NAME, version = clientVersion)))
                        pingJob =
                            scope.launch {
                                while (isActive) {
                                    delay(pingIntervalMillis)
                                    webSocket.send(encodePhoneMessage(PhonePing))
                                }
                            }
                    }
                    is SocketEvent.Text -> {
                        val message = decodeServerMessage(event.text) ?: continue
                        _state.update { reduceRemote(it, message) }
                        if (message is ServerWelcome) {
                            onWelcome()
                            _state.value.attachedSessionId?.let { session ->
                                webSocket.send(encodePhoneMessage(PhoneAttach(session)))
                            }
                        }
                    }
                    is SocketEvent.Closed -> return event
                    SocketEvent.Failed -> return null
                }
            }
            return null
        } catch (error: CancellationException) {
            webSocket.close(RemoteCloseCodes.NORMAL, null)
            throw error
        } finally {
            pingJob?.cancel()
            open = false
        }
    }

    companion object {
        const val CLIENT_NAME = "biflok-android"
        const val PING_INTERVAL_MILLIS = 30_000L
        val DEFAULT_BACKOFF_MILLIS: List<Long> = listOf(1_000L, 2_000L, 5_000L, 10_000L, 30_000L)
        val FINAL_CLOSE_CODES: Set<Int> =
            setOf(
                RemoteCloseCodes.UNAUTHENTICATED,
                RemoteCloseCodes.NO_PERSON,
                RemoteCloseCodes.DISABLED,
                RemoteCloseCodes.TRY_AGAIN_LATER,
            )

        /** `wss://<server>/admin/api/desktop/remote` (OkHttp upgrades http/https URLs itself). */
        fun socketUrl(apiBaseUrl: HttpUrl): HttpUrl = apiBaseUrl.resolve("desktop/remote") ?: error("Cannot resolve desktop/remote")
    }
}
