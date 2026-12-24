package org.biflok.android.feature.desktop

import android.graphics.Bitmap
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class DesktopScreensTest {
    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private fun remote(
        state: DesktopRemoteUiState,
        frame: Bitmap? = null,
        actions: DesktopRemoteActions = DesktopRemoteActions(),
    ) {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                DesktopRemoteScreen(state = state, frame = frame, actions = actions)
            }
        }
    }

    @Test
    fun listShowsEmptyStateMessage() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                DesktopListScreen(state = DesktopListUiState(loading = false), onRefresh = {}, onOpen = {})
            }
        }
        composeRule.onNodeWithText(DESKTOP_EMPTY_MESSAGE).assertExists()
    }

    @Test
    fun listCardsShowControlAndOpenOnTap() {
        var opened: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                DesktopListScreen(
                    state = DesktopListUiState(loading = false, me = "hugo", items = listOf(OWN_SESSION, OTHERS_SESSION)),
                    onRefresh = {},
                    onOpen = { opened = it },
                )
            }
        }
        composeRule.onNodeWithText("Hugo's PC").assertExists()
        composeRule.onNodeWithText("Phone control: allowed").assertExists()
        composeRule.onNodeWithText("Monitor only").assertExists()
        composeRule.onNodeWithTag("desktop_card_${OWN_SESSION.id}").performClick()
        assertEquals(OWN_SESSION.id, opened)
    }

    @Test
    fun runningTurnShowsStopThatCancels() {
        var stops = 0
        val state =
            DesktopRemoteUiState(
                sessionId = OWN_SESSION.id,
                remote = connectedState().copy(turn = RemoteTurn("t", "phone", "acting", 3)),
            )
        remote(state, actions = DesktopRemoteActions(onStop = { stops += 1 }))
        composeRule.onNodeWithTag("remote_send").assertDoesNotExist()
        composeRule.onNodeWithTag("remote_stop").performClick()
        assertEquals(1, stops)
        composeRule.onNodeWithText("Acting · step 3").assertExists()
    }

    @Test
    fun composerSendsWhenIdle() {
        var sends = 0
        var state by mutableStateOf(DesktopRemoteUiState(sessionId = OWN_SESSION.id, remote = connectedState()))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                DesktopRemoteScreen(
                    state = state,
                    frame = null,
                    actions = DesktopRemoteActions(onSend = { sends += 1 }),
                )
            }
        }
        composeRule.onNodeWithTag("remote_send").assertIsNotEnabled()
        state = state.copy(composer = "What is two plus two?")
        composeRule.onNodeWithTag("remote_send").assertIsEnabled().performClick()
        assertEquals(1, sends)
        composeRule.onNodeWithTag("remote_drive").assertExists()
        composeRule.onNodeWithTag("remote_watch").assertExists()
    }

    @Test
    fun confirmCardAllowsAndDeclines() {
        val answers = mutableListOf<Boolean>()
        remote(
            DesktopRemoteUiState(
                sessionId = OWN_SESSION.id,
                remote = connectedState().copy(confirm = PendingConfirm("a", "t", "Delete the file?", "irreversible")),
            ),
            actions = DesktopRemoteActions(onConfirm = { answers += it }),
        )
        composeRule.onNodeWithTag("remote_confirm_allow").performClick()
        composeRule.onNodeWithTag("remote_confirm_decline").performClick()
        assertEquals(listOf(true, false), answers)
    }

    @Test
    fun askCardSendsAnswer() {
        var sent = 0
        remote(
            DesktopRemoteUiState(
                sessionId = OWN_SESSION.id,
                answer = "Downloads",
                remote = connectedState().copy(ask = PendingAsk("a", "t", "Which folder?")),
            ),
            actions = DesktopRemoteActions(onSendAnswer = { sent += 1 }),
        )
        composeRule.onNodeWithText("? Which folder?").assertExists()
        composeRule.onNodeWithTag("remote_ask_send").performClick()
        assertEquals(1, sent)
    }

    @Test
    fun readOnlyHidesControlsAndShowsReason() {
        remote(
            DesktopRemoteUiState(
                sessionId = OTHERS_SESSION.id,
                remote = connectedState(OTHERS_SESSION),
            ),
        )
        composeRule.onNodeWithText("Monitoring only — this is Ava's PC.").assertExists()
        composeRule.onNodeWithTag("remote_composer").assertDoesNotExist()
        composeRule.onNodeWithTag("remote_refresh").assertDoesNotExist()
    }

    @Test
    fun privateFrameShowsLockCardAndRefreshCanBeDisabled() {
        var refreshes = 0
        remote(
            DesktopRemoteUiState(
                sessionId = OWN_SESSION.id,
                refreshEnabled = false,
                remote = connectedState().copy(frame = RemoteFrame("s", "2026-12-17T09:00:00Z", null, true)),
            ),
            actions = DesktopRemoteActions(onRefreshFrame = { refreshes += 1 }),
        )
        composeRule.onNodeWithTag("remote_frame_private").assertExists()
        composeRule.onNodeWithTag("remote_refresh").assertIsNotEnabled()
    }

    @Test
    fun frameBitmapIsShown() {
        remote(
            DesktopRemoteUiState(
                sessionId = OWN_SESSION.id,
                remote = connectedState().copy(frame = RemoteFrame("s", "2026-12-17T09:00:00Z", "data:image/jpeg;base64,AA==", false)),
            ),
            frame = Bitmap.createBitmap(16, 9, Bitmap.Config.ARGB_8888),
        )
        composeRule.onNodeWithTag("remote_frame").assertExists()
    }

    @Test
    fun finalCloseShowsReasonWithReconnect() {
        var reconnects = 0
        remote(
            DesktopRemoteUiState(
                sessionId = OWN_SESSION.id,
                remote = connectedState().copy(connection = RemoteConnection.Closed(4423, closeReasonText(4423))),
            ),
            actions = DesktopRemoteActions(onReconnect = { reconnects += 1 }),
        )
        composeRule.onNodeWithTag("remote_closed").assertExists()
        composeRule.onNodeWithText("Reconnect").performClick()
        assertEquals(1, reconnects)
    }

    @Test
    fun secureWindowSetsAndClearsFlagSecure() {
        var shown by mutableStateOf(true)
        composeRule.setContent {
            if (shown) SecureWindow {}
        }
        composeRule.waitForIdle()
        val flags = { composeRule.activity.window.attributes.flags and WindowManager.LayoutParams.FLAG_SECURE }
        assertTrue(flags() != 0)
        shown = false
        composeRule.waitForIdle()
        assertEquals(0, flags())
    }

    @Test
    fun frameDecoderParsesDataUrlsInMemory() {
        val frame = RemoteFixtures.serverMessage("frame") as ServerFrame
        val bytes = FrameDecoder.decodeBytes(frame.data!!)
        assertTrue(bytes != null && bytes[0] == 0xFF.toByte() && bytes[1] == 0xD8.toByte())
        assertEquals(null, FrameDecoder.decodeBytes("https://example.org/x.jpg"))
        assertEquals(null, FrameDecoder.decodeBytes("data:image/jpeg,raw"))
        assertEquals(null, FrameDecoder.decodeBytes("data:image/jpeg;base64,***"))
    }

    @Test
    fun desktopFeatureNeverWritesFramesToDiskOrAnImageLoaderCache() {
        val sources =
            File("src/main/java/org/biflok/android/feature/desktop")
                .listFiles { file -> file.extension == "kt" }
                .orEmpty()
        assertTrue(sources.isNotEmpty())
        val forbidden = listOf("coil", "AsyncImage", "FileOutputStream", "cacheDir", "filesDir", "writeBytes", "Log.")
        sources.forEach { file ->
            val text = file.readText()
            forbidden.forEach { word ->
                assertTrue("${file.name} uses $word", !text.contains(word))
            }
        }
    }
}
