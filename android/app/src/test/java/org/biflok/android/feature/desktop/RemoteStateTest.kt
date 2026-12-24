package org.biflok.android.feature.desktop

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class RemoteStateTest {
    private val sessionId = "3f2b9c4e-1a7d-4c3e-9b8a-5d6e7f8a9b0c"
    private val turnId = "6c1d0a3e-8b57-4b8e-9f24-71b2c9d8e013"

    private fun fixture(type: String) = RemoteFixtures.serverMessage(type)

    private fun attachedState(): RemoteState = reduceRemote(RemoteState(attachedSessionId = sessionId), fixture("attached"))

    @Test
    fun welcomeStoresPersonRoleAndKillSwitch() {
        val state = reduceRemote(RemoteState(), fixture("welcome"))
        assertEquals("hugo", state.person)
        assertEquals("admin", state.role)
        assertTrue(state.remoteEnabled)
        val off = reduceRemote(state, ServerWelcome(person = "hugo", role = "admin", remoteEnabled = false))
        assertFalse(off.remoteEnabled)
    }

    @Test
    fun sessionsReplaceListAndRefreshAttachedSession() {
        val state = reduceRemote(RemoteState(attachedSessionId = sessionId), fixture("sessions"))
        assertEquals(1, state.sessions.size)
        assertEquals(sessionId, state.session?.id)
        val other = reduceRemote(RemoteState(attachedSessionId = "x"), fixture("sessions"))
        assertNull(other.session)
    }

    @Test
    fun attachedReplacesLogWithHistoryAndClearsCards() {
        val before =
            RemoteState(
                attachedSessionId = sessionId,
                confirm = PendingConfirm("a", null, "t", "irreversible"),
                ask = PendingAsk("b", null, "q"),
                turn = RemoteTurn("old", "phone", "acting"),
                log = listOf(RemoteLogEntry.Notice("stale", "n")),
            )
        val state = reduceRemote(before, fixture("attached"))
        assertTrue(state.attached)
        assertTrue(state.controllable)
        assertEquals(2, state.log.size)
        assertEquals("What is on my screen?", (state.log[0] as RemoteLogEntry.User).text)
        assertEquals("Firefox, showing Biflok.", (state.log[1] as RemoteLogEntry.Assistant).text)
        assertNull(state.confirm)
        assertNull(state.ask)
        assertNull(state.turn)
        assertTrue(state.revision > before.revision)
    }

    @Test
    fun sessionStateUpdatesAttachedAndListOnly() {
        val state = reduceRemote(attachedState(), fixture("session.state"))
        assertEquals("driving", state.session?.mode)
        assertTrue(state.session!!.busy)
        assertEquals("driving", state.sessions.single().mode)
        val unrelated =
            reduceRemote(
                state,
                ServerSessionState(session = "other", state = state.session!!.copy(id = "other", mode = "watching")),
            )
        assertEquals("driving", unrelated.session?.mode)
        assertEquals(2, unrelated.sessions.size)
    }

    @Test
    fun sessionEndedMarksAttachedSessionAndDropsIt() {
        val running = reduceRemote(attachedState(), fixture("turn.started"))
        val state = reduceRemote(running, fixture("session.ended"))
        assertEquals("normal", state.endedReason)
        assertFalse(state.controllable)
        assertNull(state.turn)
        assertTrue(state.sessions.isEmpty())
        assertTrue(state.log.last() is RemoteLogEntry.Notice)
    }

    @Test
    fun turnStartedFromPcAddsUserBubbleAndRunningTurn() {
        val state = reduceRemote(attachedState(), ServerTurnStarted(id = "pc", origin = "desktop", text = "Open mail"))
        assertEquals("pc", state.turn?.id)
        assertFalse(state.phoneTurnRunning)
        assertEquals("Open mail", (state.log.last() as RemoteLogEntry.User).text)
    }

    @Test
    fun phoneTurnIsNotDuplicatedWhenServerEchoesItsStart() {
        val local = reduceLocalTurn(attachedState(), turnId, "What is on my screen?")
        assertTrue(local.turnRunning)
        assertEquals("sending", local.turn?.state)
        val started = reduceRemote(local, fixture("turn.started"))
        assertEquals(1, started.log.count { it is RemoteLogEntry.User && it.turnId == turnId })
        assertTrue(started.phoneTurnRunning)
        assertEquals("thinking", started.turn?.state)
    }

    @Test
    fun statusDeltaActionAndReplyBuildTheTurnLog() {
        var state = reduceRemote(attachedState(), fixture("turn.started"))
        state = reduceRemote(state, fixture("turn.status"))
        assertEquals("acting", state.turn?.state)
        assertEquals(3, state.turn?.step)
        state = reduceRemote(state, fixture("action"))
        val step = state.log.last() as RemoteLogEntry.Step
        assertEquals("desktop.click", step.tool)
        assertEquals("Open Downloads", step.why)
        assertEquals(3, step.step)
        state = reduceRemote(state, ServerAction(id = step.actionId, re = turnId, tool = "desktop.click", state = "failed", error = "boom"))
        assertEquals(1, state.log.count { it is RemoteLogEntry.Step })
        assertEquals("failed", (state.log.last() as RemoteLogEntry.Step).state)
        state = reduceRemote(state, fixture("turn.delta"))
        state = reduceRemote(state, ServerTurnDelta(re = turnId, text = "open."))
        val streaming = state.log.last() as RemoteLogEntry.Assistant
        assertEquals("Firefox is open.", streaming.text)
        assertTrue(streaming.streaming)
        state = reduceRemote(state, fixture("turn.reply"))
        val reply = state.log.last() as RemoteLogEntry.Assistant
        assertEquals("Firefox, showing Biflok.", reply.text)
        assertFalse(reply.streaming)
        assertEquals("done", reply.stopped)
        assertEquals(2, reply.steps)
        assertNull(state.turn)
    }

    @Test
    fun statusWithoutKnownTurnStartsATrackedPcTurn() {
        val state = reduceRemote(attachedState(), fixture("turn.status"))
        assertEquals(turnId, state.turn?.id)
        assertEquals("desktop", state.turn?.origin)
    }

    @Test
    fun replyWithoutDeltasAppendsAssistantBubble() {
        val state = reduceRemote(reduceRemote(attachedState(), fixture("turn.started")), fixture("turn.reply"))
        assertEquals("Firefox, showing Biflok.", (state.log.last() as RemoteLogEntry.Assistant).text)
    }

    @Test
    fun confirmRequestAndResolution() {
        var state = reduceRemote(attachedState(), fixture("confirm.request"))
        val confirm = assertNotNullAndGet(state.confirm)
        assertEquals("irreversible", confirm.reason)
        assertTrue(confirm.text.contains("Thunderbird"))
        state = reduceRemote(state, fixture("confirm.resolved"))
        assertNull(state.confirm)
        assertEquals("Allowed on the phone.", (state.log.last() as RemoteLogEntry.Notice).text)
        val local = reduceLocalConfirm(reduceRemote(attachedState(), fixture("confirm.request")), confirm.id)
        assertNull(local.confirm)
    }

    @Test
    fun askRequestAndResolution() {
        var state = reduceRemote(attachedState(), fixture("ask.request"))
        assertEquals("Which folder should I open?", state.ask?.question)
        state = reduceRemote(state, fixture("ask.resolved"))
        assertNull(state.ask)
        val answered =
            reduceLocalAnswer(reduceRemote(attachedState(), fixture("ask.request")), "6c1d0a3e-8b57-4b8e-9f24-71b2c9d8e011", "Downloads")
        assertNull(answered.ask)
        assertTrue((answered.log.last() as RemoteLogEntry.Notice).text.contains("Downloads"))
    }

    @Test
    fun replyClearsCardsOfThatTurn() {
        var state = reduceRemote(attachedState(), fixture("turn.started"))
        state = reduceRemote(state, fixture("confirm.request"))
        state = reduceRemote(state, fixture("ask.request"))
        state = reduceRemote(state, fixture("turn.reply"))
        assertNull(state.confirm)
        assertNull(state.ask)
    }

    @Test
    fun frameKeepsOnlyTheLatestAndClearsPendingSnapshot() {
        var state = reduceLocalSnapshot(attachedState(), "6c1d0a3e-8b57-4b8e-9f24-71b2c9d8e012")
        state = reduceRemote(state, fixture("frame"))
        assertNull(state.pendingSnapshotId)
        assertFalse(state.frame!!.private)
        assertNotNull(state.frame!!.dataUrl)
        state = reduceRemote(state, ServerFrame(re = "s2", at = "2026-12-17T09:02:00Z", data = null, private = true))
        assertTrue(state.frame!!.private)
        assertNull(state.frame!!.dataUrl)
    }

    @Test
    fun errorForPendingTurnClearsItAndShowsNotice() {
        val local = reduceLocalTurn(attachedState(), turnId, "hi")
        val state = reduceRemote(local, fixture("error"))
        assertNull(state.turn)
        assertEquals("busy", state.lastError?.code)
        assertEquals("Desktop Bee is busy with another turn.", (state.log.last() as RemoteLogEntry.Notice).text)
    }

    @Test
    fun errorForRunningTurnKeepsIt() {
        val running = reduceRemote(reduceLocalTurn(attachedState(), turnId, "hi"), fixture("turn.started"))
        val state = reduceRemote(running, ServerError(re = turnId, code = "bad_request", message = "nope"))
        assertEquals(turnId, state.turn?.id)
    }

    @Test
    fun rateLimitedSnapshotClearsPending() {
        val state = reduceRemote(reduceLocalSnapshot(attachedState(), "s"), ServerError(re = "s", code = "rate_limited", retryAfter = 2.0))
        assertNull(state.pendingSnapshotId)
    }

    @Test
    fun notAttachedErrorDropsAttachedFlag() {
        val state = reduceRemote(attachedState(), ServerError(code = "not_attached"))
        assertFalse(state.attached)
    }

    @Test
    fun pongAndUnknownLeaveStateUnchanged() {
        val state = attachedState()
        assertSame(state, reduceRemote(state, ServerPong))
        assertSame(state, reduceRemote(state, ServerUnknown("future")))
    }

    @Test
    fun connectionLossDropsAttachedButKeepsTheTarget() {
        val state = reduceConnection(attachedState(), RemoteConnection.Reconnecting(1, 1_000))
        assertFalse(state.attached)
        assertEquals(sessionId, state.attachedSessionId)
        assertEquals(RemoteConnection.Reconnecting(1, 1_000), state.connection)
    }

    @Test
    fun everyServerFixtureReducesWithoutThrowing() {
        RemoteFixtures.all("server").keys.forEach { type ->
            reduceRemote(attachedState(), fixture(type))
        }
    }

    @Test
    fun logKeysStayUniqueAcrossATurn() {
        var state = attachedState()
        listOf("turn.started", "turn.status", "action", "confirm.request", "confirm.resolved", "turn.delta", "error", "error", "turn.reply")
            .forEach { state = reduceRemote(state, fixture(it)) }
        assertEquals(
            state.log.size,
            state.log
                .map { it.key }
                .toSet()
                .size,
        )
    }

    private fun <T> assertNotNullAndGet(value: T?): T {
        assertNotNull(value)
        return value!!
    }
}
