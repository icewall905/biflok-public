package org.biflok.android.feature.mailtriage

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import kotlinx.serialization.decodeFromString
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class MailMessageScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun detail(): MailMessageDetailDto =
        BiflokJson.decodeFromString<MailMessageDetailDto>(mailTriageFixture("mail_message_detail.json"))

    private fun loadedState(): MailMessageUiState = MailMessageUiState(loading = false, message = detail())

    @Test
    fun rendersTheDetailFixture() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailMessageScreen(
                    state = loadedState(),
                    onRefresh = {},
                    onRetry = {},
                    onSetSeen = {},
                    onDownloadAttachment = {},
                )
            }
        }

        composeRule.onNodeWithTag("mail_message_subject").assertExists()
        composeRule.onNodeWithText("Lunch on Friday?").assertExists()
        composeRule.onNodeWithTag("mail_message_from", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithText("Ada <ada@example.net>").assertExists()
        // To, Cc and Reply-To fold under the sender; a tap shows them.
        composeRule.onNodeWithTag("mail_message_sender").performClick()
        composeRule.onNodeWithText("me@example.org").assertExists()
        composeRule.onNodeWithText("team@example.net").assertExists()
        composeRule.onNodeWithText("ada@example.net").assertExists()
        composeRule.onNodeWithTag("mail_message_date", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithTag("mail_message_seen_state", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithText("Unread", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithTag("mail_message_triage", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithText("Important", useUnmergedTree = true).assertExists()

        composeRule.onNodeWithTag("mail_message").performScrollToNode(hasTestTag("mail_message_text"))
        composeRule.onNodeWithText("Are you free for lunch on Friday? Ada").assertExists()

        // The attachments are listed with their download action (D8: never rendered inline).
        composeRule.onNodeWithTag("mail_message").performScrollToNode(hasTestTag("mail_attachment_2"))
        composeRule.onNodeWithText("menu.pdf").assertExists()
        composeRule.onNodeWithText("photo.jpg").assertExists()
        composeRule.onNodeWithText("47 KB · application/pdf").assertExists()
        composeRule.onNodeWithTag("mail_attachment_download_1").assertExists()
        composeRule.onNodeWithTag("mail_attachment_download_2").assertExists()

        // Mark read/unread and the compose actions are present.
        composeRule.onNodeWithContentDescription("Mark read").assertExists()
        composeRule.onNodeWithTag("mail_message_reply").assertExists()
        composeRule.onNodeWithTag("mail_message_reply_all").assertExists()
        composeRule.onNodeWithTag("mail_message_forward").assertExists()
        composeRule.onNodeWithTag("mail_message_generate_reply").assertExists()
    }

    @Test
    fun markReadAndUnreadCallBackWithTheRightFlag() {
        var seen: Boolean? = null
        var state by mutableStateOf(loadedState())
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailMessageScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onSetSeen = { seen = it },
                    onDownloadAttachment = {},
                )
            }
        }
        // The fixture message is unread: the action marks it read.
        composeRule.onNodeWithContentDescription("Mark read").assertExists()
        composeRule.onNodeWithTag("mail_message_toggle_seen").performClick()
        composeRule.waitForIdle()
        assertEquals(true, seen)

        // A read message offers the way back.
        state = loadedState().copy(message = detail().copy(unread = false))
        composeRule.waitForIdle()
        composeRule.onNodeWithContentDescription("Mark unread").assertExists()
        composeRule.onNodeWithTag("mail_message_toggle_seen").performClick()
        composeRule.waitForIdle()
        assertEquals(false, seen)
    }

    @Test
    fun composeButtonsCallBack() {
        var reply = 0
        var replyAll = 0
        var forward = 0
        var generateReply = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailMessageScreen(
                    state = loadedState(),
                    onRefresh = {},
                    onRetry = {},
                    onSetSeen = {},
                    onDownloadAttachment = {},
                    onReply = { reply += 1 },
                    onReplyAll = { replyAll += 1 },
                    onForward = { forward += 1 },
                    onGenerateReply = { generateReply += 1 },
                )
            }
        }
        composeRule.onNodeWithTag("mail_message_reply").performClick()
        composeRule.onNodeWithTag("mail_message_reply_all").performClick()
        composeRule.onNodeWithTag("mail_message_forward").performClick()
        composeRule.onNodeWithTag("mail_message_generate_reply").performClick()
        composeRule.waitForIdle()
        assertEquals(1, reply)
        assertEquals(1, replyAll)
        assertEquals(1, forward)
        assertEquals(1, generateReply)
    }

    @Test
    fun attachmentDownloadCallsBackAndShowsProgress() {
        var downloaded: Int? = null
        var state by mutableStateOf(loadedState())
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailMessageScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onSetSeen = {},
                    onDownloadAttachment = { downloaded = it },
                )
            }
        }
        composeRule.onNodeWithTag("mail_message").performScrollToNode(hasTestTag("mail_attachment_download_1"))
        composeRule.onNodeWithTag("mail_attachment_download_1").performClick()
        composeRule.waitForIdle()
        assertEquals(1, downloaded)

        // While bytes are in flight the action is disabled and says so.
        state = loadedState().copy(downloadingIndex = 1)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mail_attachment_download_1").assertIsNotEnabled()
        composeRule.onNodeWithTag("mail_attachment_downloading_1").assertExists()
    }

    @Test
    fun triageLinkOpensTheItemAndBackCallsBack() {
        var openedItem: Long? = null
        var back = 0
        var state by mutableStateOf(loadedState())
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailMessageScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onSetSeen = {},
                    onDownloadAttachment = {},
                    onOpenTriageItem = { openedItem = it },
                    onBack = { back += 1 },
                )
            }
        }
        composeRule.onNodeWithTag("mail_message_back").performClick()
        composeRule.waitForIdle()
        assertEquals(1, back)

        composeRule.onNodeWithTag("mail_message").performScrollToNode(hasTestTag("mail_message_triage_link"))
        composeRule.onNodeWithTag("mail_message_triage_link").performClick()
        composeRule.waitForIdle()
        assertEquals(9001L, openedItem)

        // An untriaged message has no decision link.
        state = loadedState().copy(message = detail().copy(triage = null))
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mail_message_triage_link").assertDoesNotExist()
        composeRule.onNodeWithTag("mail_message_triage", useUnmergedTree = true).assertDoesNotExist()
    }

    @Test
    fun loadingErrorAndEmptyStates() {
        var state by mutableStateOf(MailMessageUiState(loading = true))
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailMessageScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onSetSeen = {},
                    onDownloadAttachment = {},
                )
            }
        }
        composeRule.onNodeWithTag("mail_message_loading").assertExists()

        state = MailMessageUiState(loading = false, error = "That mail is no longer in the mailbox.", notFound = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mail_message_error").assertExists()
        composeRule.onNodeWithText("That mail is no longer in the mailbox.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)

        state = MailMessageUiState(loading = false)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mail_message_empty").assertExists()
    }

    @Test
    fun actionErrorsAndProgressRender() {
        var state by mutableStateOf(loadedState().copy(seenError = "boom", downloadError = "nope"))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailMessageScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onSetSeen = {},
                    onDownloadAttachment = {},
                )
            }
        }
        composeRule.onNodeWithTag("mail_message").performScrollToNode(hasTestTag("mail_message_download_error"))
        composeRule.onNodeWithTag("mail_message_download_error").assertExists()
        composeRule.onNodeWithTag("mail_message").performScrollToNode(hasTestTag("mail_message_seen_error"))
        composeRule.onNodeWithTag("mail_message_seen_error").assertExists()

        state = loadedState().copy(seenRunning = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mail_message").performScrollToNode(hasTestTag("mail_message_seen_running"))
        composeRule.onNodeWithTag("mail_message_seen_running").assertExists()
        composeRule.onNodeWithTag("mail_message_toggle_seen").assertIsNotEnabled()
    }

    @Test
    fun truncatedTextSaysSo() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailMessageScreen(
                    state = loadedState().copy(message = detail().copy(textTruncated = true)),
                    onRefresh = {},
                    onRetry = {},
                    onSetSeen = {},
                    onDownloadAttachment = {},
                )
            }
        }
        composeRule.onNodeWithTag("mail_message").performScrollToNode(hasTestTag("mail_message_truncated"))
        composeRule.onNodeWithTag("mail_message_truncated").assertExists()
    }

    @Test
    fun attachmentSizeLabelFormatsBytes() {
        assertEquals("500 B", attachmentSizeLabel(500))
        assertEquals("47 KB", attachmentSizeLabel(48213))
        assertEquals("1.0 MB", attachmentSizeLabel(1024 * 1024))
        assertEquals("2.5 MB", attachmentSizeLabel(2621440))
    }

    @Test
    fun sanitizedAttachmentFilenameKeepsNamesPlain() {
        // 03 §3.6: the filename is untrusted mail content — never a path, never CR/LF.
        assertEquals("menu.pdf", sanitizedAttachmentFilename("menu.pdf", 1))
        assertEquals(".._.._etc_passwd", sanitizedAttachmentFilename("../../etc/passwd", 1))
        assertEquals("a_b_c", sanitizedAttachmentFilename("a/b\\c", 1))
        assertEquals("line1__line2_", sanitizedAttachmentFilename("line1\r\nline2\n", 1))
        // Over-length names are capped at 150 characters.
        assertEquals("a".repeat(150), sanitizedAttachmentFilename("a".repeat(200), 1))
        // A blank name falls back to a neutral one.
        assertEquals("attachment-3", sanitizedAttachmentFilename("", 3))
        assertEquals("attachment-3", sanitizedAttachmentFilename("   ", 3))
    }
}
