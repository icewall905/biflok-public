package org.biflok.android.feature.desktop

/** Socket lifecycle as the screen shows it (the connection dot). */
sealed interface RemoteConnection {
    data object Idle : RemoteConnection

    data object Connecting : RemoteConnection

    data object Connected : RemoteConnection

    data class Reconnecting(
        val attempt: Int,
        val delayMillis: Long,
    ) : RemoteConnection

    /** Closed for good: the server refused us (4401/4403/4423/1013) or the client was closed. */
    data class Closed(
        val code: Int,
        val reason: String,
    ) : RemoteConnection
}

/** One line of the turn log. */
sealed interface RemoteLogEntry {
    val key: String

    data class User(
        val turnId: String?,
        val text: String,
        val at: String? = null,
        override val key: String = "user:${turnId ?: text.hashCode()}:${at.orEmpty()}",
    ) : RemoteLogEntry

    data class Assistant(
        val turnId: String?,
        val text: String,
        val streaming: Boolean = false,
        val stopped: String? = null,
        val steps: Int = 0,
        val at: String? = null,
        override val key: String = "assistant:${turnId ?: text.hashCode()}:${at.orEmpty()}",
    ) : RemoteLogEntry

    data class Step(
        val actionId: String,
        val turnId: String,
        val tool: String,
        val why: String?,
        val state: String,
        val error: String?,
        val step: Int,
        override val key: String = "action:$actionId",
    ) : RemoteLogEntry

    data class Notice(
        val text: String,
        override val key: String,
    ) : RemoteLogEntry
}

/** The turn that is running now (from this phone or typed on the PC). */
data class RemoteTurn(
    val id: String,
    /** phone | desktop */
    val origin: String,
    /** sending | thinking | acting | waiting_user */
    val state: String,
    val step: Int = 0,
    val text: String = "",
)

data class PendingConfirm(
    val id: String,
    val turnId: String?,
    val text: String,
    val reason: String,
)

data class PendingAsk(
    val id: String,
    val turnId: String?,
    val question: String,
)

/** Latest screen image, kept in memory only. [dataUrl] is never logged (see [toString]). */
data class RemoteFrame(
    val re: String,
    val at: String,
    val dataUrl: String?,
    val private: Boolean,
) {
    override fun toString(): String = "RemoteFrame(re=$re, at=$at, private=$private, data=${if (dataUrl == null) "null" else "<redacted>"})"
}

data class RemoteState(
    val connection: RemoteConnection = RemoteConnection.Idle,
    val person: String? = null,
    val role: String? = null,
    val remoteEnabled: Boolean = true,
    val sessions: List<SessionItem> = emptyList(),
    /** True once a `sessions` message arrived on this client (the list is then live). */
    val sessionsKnown: Boolean = false,
    /** The session this phone asked to attach to (kept across reconnects). */
    val attachedSessionId: String? = null,
    /** True once the server answered `attached` on the current socket. */
    val attached: Boolean = false,
    val session: SessionItem? = null,
    val endedReason: String? = null,
    val log: List<RemoteLogEntry> = emptyList(),
    val turn: RemoteTurn? = null,
    val confirm: PendingConfirm? = null,
    val ask: PendingAsk? = null,
    val frame: RemoteFrame? = null,
    val pendingSnapshotId: String? = null,
    val lastError: ServerError? = null,
    /** Increases with every log change so the screen can scroll to the end. */
    val revision: Long = 0,
) {
    val turnRunning: Boolean get() = turn != null

    val controllable: Boolean get() = session?.controllable == true && endedReason == null

    /** A turn this phone started is running; the foreground service follows these. */
    val phoneTurnRunning: Boolean get() = turn?.origin == ORIGIN_PHONE

    companion object {
        const val ORIGIN_PHONE = "phone"
        const val ORIGIN_DESKTOP = "desktop"
        const val MAX_LOG_ENTRIES = 200
    }
}

/** Pure reducer: applies one server message. Unknown messages leave the state unchanged. */
fun reduceRemote(
    state: RemoteState,
    message: ServerMessage,
): RemoteState =
    when (message) {
        is ServerWelcome ->
            state.copy(person = message.person, role = message.role, remoteEnabled = message.remoteEnabled)
        is ServerSessions -> {
            val current = state.attachedSessionId?.let { id -> message.items.firstOrNull { it.id == id } }
            state.copy(sessions = message.items, sessionsKnown = true, session = current ?: state.session)
        }
        is ServerAttached ->
            state
                .copy(
                    attachedSessionId = message.session,
                    attached = true,
                    session = message.state,
                    sessions = state.sessions.upsert(message.state),
                    endedReason = null,
                    log = message.history.mapIndexed { index, entry -> entry.toLogEntry(index) },
                    turn = null,
                    confirm = null,
                    ask = null,
                    lastError = null,
                ).bump()
        is ServerSessionState -> {
            val sessions = state.sessions.upsert(message.state)
            if (message.session == state.attachedSessionId) {
                state.copy(session = message.state, sessions = sessions)
            } else {
                state.copy(sessions = sessions)
            }
        }
        is ServerSessionEnded -> {
            val sessions = state.sessions.filterNot { it.id == message.session }
            if (message.session == state.attachedSessionId) {
                state
                    .copy(
                        sessions = sessions,
                        endedReason = message.reason.ifBlank { "ended" },
                        attached = false,
                        turn = null,
                        confirm = null,
                        ask = null,
                        pendingSnapshotId = null,
                    ).appendLog(RemoteLogEntry.Notice("Desktop Bee stopped on the PC.", "ended:${state.revision}"))
            } else {
                state.copy(sessions = sessions)
            }
        }
        is ServerTurnStarted -> {
            val hasUser = state.log.any { it is RemoteLogEntry.User && it.turnId == message.id }
            val started =
                state.copy(
                    turn =
                        RemoteTurn(
                            id = message.id,
                            origin = message.origin,
                            state = "thinking",
                            text = message.text,
                        ),
                    lastError = null,
                )
            if (hasUser || message.text.isBlank()) {
                started.bump()
            } else {
                started.appendLog(RemoteLogEntry.User(turnId = message.id, text = message.text))
            }
        }
        is ServerTurnStatus -> {
            val turn = state.turn
            val updated =
                if (turn != null && turn.id == message.re) {
                    turn.copy(state = message.state, step = message.step)
                } else if (turn == null) {
                    // Attached mid-turn: the PC's turn was already running.
                    RemoteTurn(
                        id = message.re,
                        origin = RemoteState.ORIGIN_DESKTOP,
                        state = message.state,
                        step = message.step,
                    )
                } else {
                    turn
                }
            state.copy(turn = updated)
        }
        is ServerTurnDelta -> {
            val index = state.log.indexOfLast { it is RemoteLogEntry.Assistant && it.turnId == message.re }
            if (index >= 0) {
                val entry = state.log[index] as RemoteLogEntry.Assistant
                state.replaceLog(index, entry.copy(text = entry.text + message.text, streaming = true))
            } else {
                state.appendLog(RemoteLogEntry.Assistant(turnId = message.re, text = message.text, streaming = true))
            }
        }
        is ServerAction -> {
            val index = state.log.indexOfFirst { it is RemoteLogEntry.Step && it.actionId == message.id }
            val step =
                RemoteLogEntry.Step(
                    actionId = message.id,
                    turnId = message.re,
                    tool = message.tool,
                    why = message.why,
                    state = message.state,
                    error = message.error,
                    step = state.turn?.takeIf { it.id == message.re }?.step ?: 0,
                )
            if (index >= 0) {
                val previous = state.log[index] as RemoteLogEntry.Step
                state.replaceLog(index, step.copy(step = previous.step))
            } else {
                state.appendLog(step)
            }
        }
        is ServerConfirmRequest ->
            state.copy(
                confirm =
                    PendingConfirm(
                        id = message.id,
                        turnId = message.re,
                        text = message.text,
                        reason = message.reason,
                    ),
            )
        is ServerConfirmResolved -> {
            val resolved = if (state.confirm?.id == message.re) state.copy(confirm = null) else state
            val verdict = if (message.ok) "Allowed" else "Declined"
            val who =
                when (message.by) {
                    "phone" -> "on the phone"
                    "desktop" -> "on the PC"
                    "timeout" -> "after no answer"
                    else -> message.by
                }
            resolved.appendLog(RemoteLogEntry.Notice("$verdict $who.", "confirm:${message.re}"))
        }
        is ServerAskRequest ->
            state.copy(ask = PendingAsk(id = message.id, turnId = message.re, question = message.question))
        is ServerAskResolved -> if (state.ask?.id == message.re) state.copy(ask = null) else state
        is ServerFrame ->
            state.copy(
                frame = RemoteFrame(re = message.re, at = message.at, dataUrl = message.data, private = message.private),
                pendingSnapshotId = if (state.pendingSnapshotId == message.re) null else state.pendingSnapshotId,
            )
        is ServerTurnReply -> {
            val index = state.log.indexOfLast { it is RemoteLogEntry.Assistant && it.turnId == message.re }
            val withReply =
                if (index >= 0) {
                    val entry = state.log[index] as RemoteLogEntry.Assistant
                    state.replaceLog(
                        index,
                        entry.copy(
                            text = message.text.ifBlank { entry.text },
                            streaming = false,
                            stopped = message.stopped,
                            steps = message.steps,
                        ),
                    )
                } else if (message.text.isNotBlank() || message.stopped != null) {
                    state.appendLog(
                        RemoteLogEntry.Assistant(
                            turnId = message.re,
                            text = message.text,
                            stopped = message.stopped,
                            steps = message.steps,
                        ),
                    )
                } else {
                    state
                }
            withReply.copy(
                turn = if (withReply.turn?.id == message.re) null else withReply.turn,
                confirm = withReply.confirm?.takeUnless { it.turnId == message.re },
                ask = withReply.ask?.takeUnless { it.turnId == message.re },
            )
        }
        is ServerError -> {
            val failedTurn = message.re != null && state.turn?.id == message.re && state.turn.state == "sending"
            val cleared =
                state.copy(
                    lastError = message,
                    turn = if (failedTurn) null else state.turn,
                    pendingSnapshotId = if (message.re != null && message.re == state.pendingSnapshotId) null else state.pendingSnapshotId,
                    attached = if (message.code == RemoteErrorCodes.NOT_ATTACHED) false else state.attached,
                )
            cleared.appendLog(RemoteLogEntry.Notice(remoteErrorText(message), "error:${state.revision}"))
        }
        ServerPong -> state
        is ServerUnknown -> state
    }

/** This phone sent `turn`: show the bubble now and treat the turn as running (STOP visible). */
fun reduceLocalTurn(
    state: RemoteState,
    id: String,
    text: String,
): RemoteState =
    state
        .copy(
            turn = RemoteTurn(id = id, origin = RemoteState.ORIGIN_PHONE, state = "sending", text = text),
            lastError = null,
        ).appendLog(RemoteLogEntry.User(turnId = id, text = text))

/** This phone answered a confirm or ask card: hide it until the server confirms. */
fun reduceLocalConfirm(
    state: RemoteState,
    actionId: String,
): RemoteState = if (state.confirm?.id == actionId) state.copy(confirm = null) else state

fun reduceLocalAnswer(
    state: RemoteState,
    actionId: String,
    text: String,
): RemoteState =
    if (state.ask?.id == actionId) {
        state.copy(ask = null).appendLog(RemoteLogEntry.Notice("You answered: $text", "answer:$actionId"))
    } else {
        state
    }

fun reduceLocalSnapshot(
    state: RemoteState,
    id: String,
): RemoteState = state.copy(pendingSnapshotId = id)

/** Socket state changed. A new socket is not attached until the server says so again. */
fun reduceConnection(
    state: RemoteState,
    connection: RemoteConnection,
): RemoteState =
    when (connection) {
        RemoteConnection.Connected -> state.copy(connection = connection)
        else -> state.copy(connection = connection, attached = false, pendingSnapshotId = null)
    }

fun remoteErrorText(error: ServerError): String =
    when (error.code) {
        RemoteErrorCodes.NOT_ATTACHED -> "Not connected to this PC yet."
        RemoteErrorCodes.NOT_CONTROLLABLE -> "This PC can't be controlled from your phone."
        RemoteErrorCodes.BUSY -> "Desktop Bee is busy with another turn."
        RemoteErrorCodes.OFFLINE -> "The PC is offline."
        RemoteErrorCodes.DISABLED -> "Phone control is turned off on the server."
        RemoteErrorCodes.RATE_LIMITED -> "Wait a moment before refreshing again."
        RemoteErrorCodes.TIMEOUT -> "The PC didn't answer in time."
        RemoteErrorCodes.BAD_REQUEST -> error.message.ifBlank { "The server refused that request." }
        else -> error.message.ifBlank { "Something went wrong (${error.code})." }
    }

/** Text for a socket the server closed for good. */
fun closeReasonText(code: Int): String =
    when (code) {
        RemoteCloseCodes.UNAUTHENTICATED -> "Your session expired. Sign in again."
        RemoteCloseCodes.NO_PERSON -> "This account isn't linked to a person, so it can't use Desktop Bee."
        RemoteCloseCodes.DISABLED -> "Phone control is turned off on the server."
        RemoteCloseCodes.TRY_AGAIN_LATER -> "Too many phones are connected. Close one and try again."
        else -> "Disconnected."
    }

private fun RemoteHistoryEntry.toLogEntry(index: Int): RemoteLogEntry =
    if (role == "user") {
        RemoteLogEntry.User(turnId = null, text = text, at = at, key = "history:$index")
    } else {
        RemoteLogEntry.Assistant(turnId = null, text = text, at = at, key = "history:$index")
    }

private fun List<SessionItem>.upsert(item: SessionItem): List<SessionItem> =
    if (any { it.id == item.id }) map { if (it.id == item.id) item else it } else this + item

private fun RemoteState.bump(): RemoteState = copy(revision = revision + 1)

private fun RemoteState.appendLog(entry: RemoteLogEntry): RemoteState =
    copy(
        log = (log + entry).takeLast(RemoteState.MAX_LOG_ENTRIES),
        revision =
            revision + 1,
    )

private fun RemoteState.replaceLog(
    index: Int,
    entry: RemoteLogEntry,
): RemoteState = copy(log = log.toMutableList().also { it[index] = entry }, revision = revision + 1)
