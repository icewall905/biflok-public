package org.biflok.android.feature.desktop

import android.graphics.Bitmap
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.settings.DesktopToggles
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class DesktopViewModelsTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private fun <T : ViewModel> TestScope.create(
        store: ViewModelStore,
        factory: ViewModelProvider.Factory,
        type: Class<T>,
    ): T = ViewModelProvider(store, factory)[type].also { runCurrent() }

    private fun TestScope.remoteVm(
        link: FakeRemoteLink,
        store: ViewModelStore = ViewModelStore(),
        started: MutableList<String> = mutableListOf(),
        toggles: FakeToggles = FakeToggles(),
        decode: (String) -> Bitmap? = { null },
    ): DesktopRemoteViewModel =
        create(
            store,
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    DesktopRemoteViewModel(
                        link = link,
                        sessionId = OWN_SESSION.id,
                        toggles = toggles,
                        onPhoneTurnStarted = { started += it },
                        decodeDispatcher = dispatcher,
                        decodeFrame = decode,
                    ) as T
            },
            DesktopRemoteViewModel::class.java,
        )

    @Test
    fun listLoadsFromRestThenFollowsSocketSessions() =
        runTest(dispatcher) {
            val link = FakeRemoteLink()
            val store = ViewModelStore()
            val vm =
                create(
                    store,
                    DesktopListViewModel.factory(load = { Outcome.Ok(listOf(OWN_SESSION, OTHERS_SESSION)) }, link = link),
                    DesktopListViewModel::class.java,
                )
            assertEquals(2, vm.uiState.value.items.size)
            assertFalse(vm.uiState.value.loading)
            assertEquals(1, link.holders)

            link.state.value = connectedState()
            runCurrent()
            assertEquals(listOf(OWN_SESSION), vm.uiState.value.items)
            assertEquals("hugo", vm.uiState.value.me)

            store.clear()
            assertEquals(0, link.holders)
        }

    @Test
    fun listShowsErrorWhenRestFailsAndNoSocketList() =
        runTest(dispatcher) {
            val vm =
                create(
                    ViewModelStore(),
                    DesktopListViewModel.factory(load = { Outcome.Err(ApiError.Offline) }, link = null),
                    DesktopListViewModel::class.java,
                )
            assertEquals(ApiError.UNREACHABLE_MESSAGE, vm.uiState.value.error)
            assertTrue(
                vm.uiState.value.items
                    .isEmpty(),
            )
        }

    @Test
    fun othersAndControlTexts() {
        assertTrue(OTHERS_SESSION.isOthers("hugo"))
        assertFalse(OWN_SESSION.isOthers("hugo"))
        assertEquals("Monitor only", OTHERS_SESSION.controlText("hugo"))
        assertEquals("Phone control: allowed", OWN_SESSION.controlText("hugo"))
        assertEquals("Phone control: off on PC", OWN_SESSION.copy(remoteAllowed = false, controllable = false).controlText("hugo"))
        // Before the socket's welcome: another person's item has remote_allowed but is not controllable.
        assertTrue(OTHERS_SESSION.isOthers(null))
    }

    @Test
    fun remoteAcquiresAttachesAndSendsATurnAndKeepsLetItDrive() =
        runTest(dispatcher) {
            val link = FakeRemoteLink(connectedState())
            val started = mutableListOf<String>()
            val vm = remoteVm(link, started = started)
            assertEquals(listOf("acquire", "attach:${OWN_SESSION.id}"), link.calls)

            assertFalse(vm.uiState.value.canSend)
            vm.onComposerChange("What is on my screen?")
            vm.setLetItDrive(true)
            runCurrent()
            assertTrue(vm.uiState.value.canSend)
            vm.sendOrStop()
            runCurrent()

            assertTrue("turn:What is on my screen?:true" in link.calls)
            assertEquals(listOf(OWN_SESSION.id), started)
            assertEquals("", vm.uiState.value.composer)
            assertTrue(vm.uiState.value.letItDrive)
            assertTrue(vm.uiState.value.remote.turnRunning)

            // While the turn runs the same button is STOP and cancels immediately.
            vm.sendOrStop()
            assertTrue("cancel:turn-1" in link.calls)
            vm.stop()
            assertEquals(2, link.calls.count { it == "cancel:turn-1" })
        }

    @Test
    fun confirmAndAnswerAreSentForTheShownCards() =
        runTest(dispatcher) {
            val link = FakeRemoteLink(connectedState())
            val vm = remoteVm(link)
            link.state.update {
                it.copy(confirm = PendingConfirm("a1", "t", "Delete?", "irreversible"), ask = PendingAsk("a2", "t", "Which?"))
            }
            runCurrent()
            vm.confirm(false)
            assertTrue("confirm:a1:false" in link.calls)
            vm.sendAnswer()
            assertFalse(link.calls.any { it.startsWith("answer") })
            vm.onAnswerChange("Downloads")
            vm.sendAnswer()
            runCurrent()
            assertTrue("answer:a2:Downloads" in link.calls)
            assertEquals("", vm.uiState.value.answer)
        }

    @Test
    fun refreshIsDisabledForASecondAfterASnapshot() =
        runTest(dispatcher) {
            val link = FakeRemoteLink(connectedState())
            val vm = remoteVm(link)
            vm.refreshFrame()
            vm.refreshFrame()
            assertEquals(1, link.calls.count { it == "snapshot" })
            assertFalse(vm.uiState.value.refreshEnabled)
            advanceTimeBy(SNAPSHOT_MIN_INTERVAL_MILLIS - 1)
            runCurrent()
            assertFalse(vm.uiState.value.refreshEnabled)
            advanceTimeBy(2)
            runCurrent()
            assertTrue(vm.uiState.value.refreshEnabled)
            vm.refreshFrame()
            assertEquals(2, link.calls.count { it == "snapshot" })
        }

    @Test
    fun liveViewAsksForAFrameEverySecondWhileShownAndNeverTwoAtOnce() =
        runTest(dispatcher) {
            val link = FakeRemoteLink(connectedState())
            val vm = remoteVm(link)
            vm.setLiveView(true)
            runCurrent()
            assertEquals(1, link.calls.count { it == "snapshot" })
            link.state.update { it.copy(pendingSnapshotId = "snap-1") }
            advanceTimeBy(LIVE_FRAME_INTERVAL_MILLIS + 1)
            runCurrent()
            assertEquals(1, link.calls.count { it == "snapshot" })
            link.state.update { it.copy(pendingSnapshotId = null) }
            advanceTimeBy(LIVE_FRAME_INTERVAL_MILLIS + 1)
            runCurrent()
            assertEquals(2, link.calls.count { it == "snapshot" })
            vm.setLiveView(false)
            advanceTimeBy(LIVE_FRAME_INTERVAL_MILLIS * 5)
            runCurrent()
            assertEquals(2, link.calls.count { it == "snapshot" })
        }

    @Test
    fun readOnlySessionsCannotSendOrSnapshot() =
        runTest(dispatcher) {
            val link = FakeRemoteLink(connectedState(OWN_SESSION.copy(remoteAllowed = false, controllable = false)))
            val vm = remoteVm(link)
            vm.onComposerChange("hi")
            runCurrent()
            assertEquals("Turn on 'Allow control from my phone' on the PC.", vm.uiState.value.readOnlyReason)
            vm.sendOrStop()
            vm.refreshFrame()
            assertFalse(link.calls.any { it.startsWith("turn") || it == "snapshot" })

            link.state.value = connectedState(OTHERS_SESSION).copy(attachedSessionId = OTHERS_SESSION.id)
            runCurrent()
            assertEquals("Monitoring only — this is Ava's PC.", vm.uiState.value.readOnlyReason)
            link.state.update { it.copy(remoteEnabled = false) }
            runCurrent()
            assertEquals("Phone control is turned off on the server.", vm.uiState.value.readOnlyReason)
        }

    @Test
    fun watchToggleIsOptimisticUntilThePcReportsItsMode() =
        runTest(dispatcher) {
            val link = FakeRemoteLink(connectedState())
            val vm = remoteVm(link)
            vm.setWatching(true)
            runCurrent()
            assertTrue("watch:true" in link.calls)
            assertTrue(vm.uiState.value.watching)
            link.state.update { it.copy(session = it.session!!.copy(mode = "idle", busy = true)) }
            runCurrent()
            assertTrue(vm.uiState.value.watching)
            link.state.update { it.copy(session = it.session!!.copy(mode = "watching")) }
            runCurrent()
            assertTrue(vm.uiState.value.watching)
            assertNull(vm.uiState.value.watchRequest)
        }

    private class FakeToggles(
        var saved: DesktopToggles = DesktopToggles(),
    ) : DesktopToggleStore {
        val pcs = mutableSetOf<String>()

        override suspend fun load(pc: String): DesktopToggles = saved.also { pcs += pc }

        override suspend fun saveLetItDrive(
            pc: String,
            on: Boolean,
        ) {
            pcs += pc
            saved = saved.copy(letItDrive = on)
        }

        override suspend fun saveWatch(
            pc: String,
            on: Boolean,
        ) {
            pcs += pc
            saved = saved.copy(watch = on)
        }
    }

    private fun FakeRemoteLink.mode(mode: String) = state.update { it.copy(session = it.session!!.copy(mode = mode)) }

    @Test
    fun watchStaysOnThroughATurn() =
        runTest(dispatcher) {
            val link = FakeRemoteLink(connectedState(OWN_SESSION.copy(mode = "watching")))
            val vm = remoteVm(link)
            listOf("driving", "asking", "watching").forEach { mode ->
                link.mode(mode)
                runCurrent()
                assertTrue(mode, vm.uiState.value.watching)
            }
            assertTrue(link.calls.none { it.startsWith("watch:") })
        }

    @Test
    fun togglesAreRememberedForThePc() =
        runTest(dispatcher) {
            val toggles = FakeToggles()
            val session = OWN_SESSION.copy(deviceName = "workpc")
            val first = remoteVm(FakeRemoteLink(connectedState(session)), toggles = toggles)
            first.setLetItDrive(true)
            first.setWatching(true)
            runCurrent()
            assertEquals(DesktopToggles(letItDrive = true, watch = true), toggles.saved)
            assertEquals(setOf("Hugo's workpc"), toggles.pcs)

            // The PC started again and is idle: both come back, and Watch is asked for once.
            val link = FakeRemoteLink(connectedState(session))
            val second = remoteVm(link, toggles = toggles)
            assertTrue(second.uiState.value.letItDrive)
            assertTrue(second.uiState.value.watching)
            assertEquals(1, link.calls.count { it == "watch:true" })
        }

    @Test
    fun watchSwitchedOffOnThePcIsRememberedToo() =
        runTest(dispatcher) {
            val toggles = FakeToggles(DesktopToggles(watch = true))
            val link = FakeRemoteLink(connectedState(OWN_SESSION.copy(mode = "watching")))
            val vm = remoteVm(link, toggles = toggles)
            link.mode("idle")
            runCurrent()
            assertFalse(vm.uiState.value.watching)
            assertFalse(toggles.saved.watch)
            assertTrue(link.calls.none { it.startsWith("watch:") })
        }

    @Test
    fun framesAreDecodedOffMainAndDroppedOnLeave() =
        runTest(dispatcher) {
            val link = FakeRemoteLink(connectedState())
            val bitmap = Bitmap.createBitmap(4, 4, Bitmap.Config.ARGB_8888)
            val decoded = mutableListOf<String>()
            val store = ViewModelStore()
            val vm =
                remoteVm(link, store = store) {
                    decoded += it
                    bitmap
                }
            val frame = RemoteFixtures.serverMessage("frame") as ServerFrame
            link.state.update { reduceRemote(it, frame) }
            runCurrent()
            assertSame(bitmap, vm.frame.value)
            assertEquals(listOf(frame.data), decoded)

            link.state.update { reduceRemote(it, ServerFrame(re = "p", at = "2026-12-17T09:02:00Z", private = true)) }
            runCurrent()
            assertNull(vm.frame.value)

            store.clear()
            assertNull(vm.frame.value)
            assertTrue(link.calls.containsAll(listOf("detach", "clearFrame", "release")))
            assertEquals(0, link.holders)
        }

    @Test
    fun leavingDuringAPhoneTurnKeepsTheAttachmentForTheService() =
        runTest(dispatcher) {
            val link = FakeRemoteLink(connectedState())
            val store = ViewModelStore()
            val vm = remoteVm(link, store = store)
            vm.onComposerChange("hi")
            runCurrent()
            vm.sendOrStop()
            store.clear()
            assertFalse("detach" in link.calls)
            assertTrue("release" in link.calls)
        }
}
