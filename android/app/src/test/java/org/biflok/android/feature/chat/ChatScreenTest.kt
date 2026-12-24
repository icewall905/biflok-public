package org.biflok.android.feature.chat

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertWidthIsAtLeast
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class ChatScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun composerAcceptsTextAndSends() {
        var state by mutableStateOf(ChatUiState(loading = false, threadId = "thread-1"))
        var sent = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ChatContent(
                    state = state,
                    onComposerChange = { state = state.copy(composerText = it) },
                    onSend = { sent += 1 },
                    onStop = {},
                    onRetry = {},
                    onNewChat = {},
                    onPickPhoto = {},
                    onRemovePhoto = {},
                    onMic = {},
                )
            }
        }

        composeRule.onNodeWithTag("chat_empty").assertExists()
        composeRule.onNodeWithTag("chat_send").assertIsNotEnabled()
        composeRule.onNodeWithTag("chat_input").performTextReplacement("What is two plus two?")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("chat_send").assertIsEnabled().performClick()
        composeRule.waitForIdle()
        assertEquals(1, sent)
    }

    @Test
    fun streamingShowsStopDisablesComposerAndRendersMarkdownReply() {
        var stopped = 0
        val state =
            ChatUiState(
                loading = false,
                threadId = "thread-1",
                messages =
                    listOf(
                        ChatMessage(1, ChatRole.User, "What is two plus two?"),
                        ChatMessage(2, ChatRole.Assistant, "**Four.** Two plus two is four."),
                    ),
                streaming = true,
                progressUpdates = listOf("Checking the answer"),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ChatContent(
                    state = state,
                    onComposerChange = {},
                    onSend = {},
                    onStop = { stopped += 1 },
                    onRetry = {},
                    onNewChat = {},
                    onPickPhoto = {},
                    onRemovePhoto = {},
                    onMic = {},
                )
            }
        }

        composeRule.onNodeWithTag("chat_bubble_user").assertExists()
        composeRule.onNodeWithTag("chat_bubble_assistant").assertExists()
        composeRule.onNodeWithTag("chat_markdown").assertExists()
        composeRule.waitUntil(timeoutMillis = 20_000) {
            composeRule
                .onAllNodesWithText("Four.", substring = true, useUnmergedTree = true)
                .fetchSemanticsNodes()
                .isNotEmpty()
        }
        composeRule.onNodeWithText("Four.", substring = true, useUnmergedTree = true).assertExists()
        composeRule.onNodeWithText("• Checking the answer").assertExists()
        composeRule.onNodeWithTag("chat_input").assertIsNotEnabled()
        composeRule.onNodeWithTag("chat_send").assertDoesNotExist()
        composeRule.onNodeWithTag("chat_stop").assertIsDisplayed().performClick()
        composeRule.waitForIdle()
        assertEquals(1, stopped)
    }

    @Test
    fun errorStateShowsMessageAndRetry() {
        var retried = 0
        var state by
            mutableStateOf(
                ChatUiState(
                    loading = false,
                    error = "Conversation model unavailable",
                    canRetry = true,
                    composerText = "What is two plus two?",
                ),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ChatContent(
                    state = state,
                    onComposerChange = { state = state.copy(composerText = it) },
                    onSend = {},
                    onStop = {},
                    onRetry = { retried += 1 },
                    onNewChat = {},
                    onPickPhoto = {},
                    onRemovePhoto = {},
                    onMic = {},
                )
            }
        }

        composeRule.onNodeWithTag("chat_error").assertExists()
        composeRule.onNodeWithText("Conversation model unavailable").assertExists()
        composeRule.onNodeWithTag("chat_retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)

        state = state.copy(recording = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("chat_retry").assertIsNotEnabled()

        state = state.copy(recording = false, transcribing = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("chat_retry").assertIsNotEnabled()

        state = state.copy(transcribing = false, photoBusy = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("chat_retry").assertIsNotEnabled()

        state = state.copy(photoBusy = false)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("chat_retry").assertIsEnabled()
    }

    @Test
    fun attachedPhotoMicAndNewChatControlsCallBack() {
        var state by
            mutableStateOf(
                ChatUiState(
                    loading = false,
                    threadId = "thread-1",
                    pendingImages = listOf("data:image/jpeg;base64,AAAA"),
                    micError = "Microphone permission is needed to record.",
                ),
            )
        var removed = -1
        var newChats = 0
        var mics = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ChatContent(
                    state = state,
                    onComposerChange = { state = state.copy(composerText = it) },
                    onSend = {},
                    onStop = {},
                    onRetry = {},
                    onNewChat = { newChats += 1 },
                    onPickPhoto = {},
                    onRemovePhoto = { removed = it },
                    onMic = { mics += 1 },
                )
            }
        }

        composeRule
            .onNodeWithTag("chat_remove_photo_0")
            .assertWidthIsAtLeast(48.dp)
            .assertHeightIsAtLeast(48.dp)
            .performClick()
        composeRule.onNodeWithTag("chat_mic").performClick()
        composeRule.onNodeWithTag("chat_new").performClick()
        composeRule.waitForIdle()
        assertEquals(0, removed)
        assertEquals(1, mics)
        assertEquals(1, newChats)
        composeRule.onNodeWithTag("chat_mic_error").assertExists()
        composeRule.onNodeWithText("Microphone permission is needed to record.").assertExists()
        assertTrue(state.pendingImages.isNotEmpty())

        state =
            state.copy(
                pendingImages = emptyList(),
                micError = null,
                composerText = "What is two plus two?",
                recording = true,
            )
        composeRule.waitForIdle()
        composeRule.onNodeWithContentDescription("Stop recording").assertExists()
        composeRule.onNodeWithTag("chat_send").assertIsNotEnabled()

        state =
            state.copy(
                recording = false,
                transcribing = true,
            )
        composeRule.waitForIdle()
        composeRule.onNodeWithContentDescription("Transcribing your message…").assertExists()
        composeRule.onNodeWithTag("chat_mic").assertIsNotEnabled()
        composeRule.onNodeWithTag("chat_send").assertIsNotEnabled()
        composeRule.onNodeWithText("Transcribing…").assertExists()

        state =
            state.copy(
                transcribing = false,
                photoBusy = true,
            )
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("chat_photo_busy").assertExists()
        composeRule.onNodeWithTag("chat_send").assertIsNotEnabled()
    }
}
