package org.biflok.android.feature.desktop

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

internal val OWN_SESSION =
    SessionItem(
        id = "3f2b9c4e-1a7d-4c3e-9b8a-5d6e7f8a9b0c",
        person = "hugo",
        personName = "Hugo",
        platform = "kde-wayland",
        clientVersion = "0.1.0",
        startedAt = "2026-12-17T09:00:00Z",
        mode = "idle",
        remoteAllowed = true,
        controllable = true,
        busy = false,
        activeApp = "firefox",
    )

internal val OTHERS_SESSION =
    OWN_SESSION.copy(id = "other", person = "ava", personName = "Ava", controllable = false, activeApp = null)

internal fun connectedState(session: SessionItem = OWN_SESSION): RemoteState =
    RemoteState(
        connection = RemoteConnection.Connected,
        person = "hugo",
        role = "admin",
        sessions = listOf(session),
        sessionsKnown = true,
        attachedSessionId = session.id,
        attached = true,
        session = session,
    )

/** Records every call; tests drive [state] directly. */
internal class FakeRemoteLink(
    initial: RemoteState = RemoteState(),
) : RemoteLink {
    override val state = MutableStateFlow(initial)
    val calls = mutableListOf<String>()
    var holders = 0
    var sendResult: Boolean = true
    private var ids = 0

    override fun connect() {
        calls += "connect"
    }

    override fun acquire() {
        holders += 1
        calls += "acquire"
    }

    override fun release() {
        holders -= 1
        calls += "release"
    }

    override fun attach(session: String) {
        calls += "attach:$session"
    }

    override fun detach() {
        calls += "detach"
    }

    override fun sendTurn(
        text: String,
        allowActions: Boolean,
        speak: Boolean,
    ): String? {
        calls += "turn:$text:$allowActions"
        if (!sendResult) return null
        val id = "turn-${++ids}"
        state.update { reduceLocalTurn(it, id, text) }
        return id
    }

    override fun cancel(turnId: String): Boolean {
        calls += "cancel:$turnId"
        return sendResult
    }

    override fun confirm(
        actionId: String,
        ok: Boolean,
    ): Boolean {
        calls += "confirm:$actionId:$ok"
        state.update { reduceLocalConfirm(it, actionId) }
        return sendResult
    }

    override fun answer(
        actionId: String,
        text: String,
    ): Boolean {
        calls += "answer:$actionId:$text"
        state.update { reduceLocalAnswer(it, actionId, text) }
        return sendResult
    }

    override fun snapshot(): String? {
        calls += "snapshot"
        return if (sendResult) "snap-${++ids}" else null
    }

    override fun watch(on: Boolean): Boolean {
        calls += "watch:$on"
        return sendResult
    }

    override fun clearFrame() {
        calls += "clearFrame"
        state.update { it.copy(frame = null) }
    }
}
