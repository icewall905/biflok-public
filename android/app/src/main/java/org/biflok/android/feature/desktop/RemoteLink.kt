package org.biflok.android.feature.desktop

import kotlinx.coroutines.flow.StateFlow

/** What the Desktop screens and [RemoteTurnService] need from the phone socket ([RemoteClient]). */
interface RemoteLink {
    val state: StateFlow<RemoteState>

    fun connect()

    fun acquire()

    fun release()

    fun attach(session: String)

    fun detach()

    fun sendTurn(
        text: String,
        allowActions: Boolean,
        speak: Boolean = false,
    ): String?

    fun cancel(turnId: String): Boolean

    fun confirm(
        actionId: String,
        ok: Boolean,
    ): Boolean

    fun answer(
        actionId: String,
        text: String,
    ): Boolean

    fun snapshot(): String?

    fun watch(on: Boolean): Boolean

    /** Forgets the latest frame (leaving the screen); frames live in memory only. */
    fun clearFrame()
}
