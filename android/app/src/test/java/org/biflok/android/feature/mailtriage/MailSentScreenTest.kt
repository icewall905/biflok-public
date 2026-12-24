package org.biflok.android.feature.mailtriage

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.createComposeRule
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

/** The Sent list (MC-23, 04 §4.4 / §4.6). */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class MailSentScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun rows(): List<SentMailDto> = BiflokJson.decodeFromString(mailTriageFixture("mail_sent_list.json"))

    @Test
    fun rowsShowTheColumnsAndOpenTheirDetail() {
        var state by mutableStateOf(MailSentUiState(loading = false, rows = rows()))
        var selected: MailTab? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailSentScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onToggle = { id -> state = state.copy(openId = if (state.openId == id) null else id) },
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onSelectTab = { selected = it },
                )
            }
        }

        composeRule.onNodeWithTag("mail_tab_sent").assertExists()
        composeRule
            .onNodeWithTag("mail_sent_subject_501", useUnmergedTree = true)
            .assertTextContains("Re: Lunch on Friday?")
        composeRule
            .onNodeWithTag("mail_sent_to_501", useUnmergedTree = true)
            .assertTextContains("To: ada@example.net")
        composeRule.onNodeWithTag("mail_sent_status_501", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithTag("mail_sent_detail_501", useUnmergedTree = true).assertDoesNotExist()

        // The failed row: tapping it shows the 03 §3.7 message for its code and the excerpt.
        composeRule.onNodeWithTag("mail_sent").performScrollToNode(hasTestTag("mail_sent_row_500"))
        composeRule
            .onNodeWithTag("mail_sent_to_500", useUnmergedTree = true)
            .assertTextContains("hugo@example.net, team@example.net", substring = true)
        composeRule.onNodeWithTag("mail_sent_row_500").performClick()
        composeRule.waitForIdle()
        composeRule
            .onNodeWithTag("mail_sent_error_500", useUnmergedTree = true)
            .assertTextContains("The mail server refused one of the addresses.")

        // A Postmaster reply's detail shows the instruction it was given.
        val postmaster = rows()[2]
        composeRule.onNodeWithTag("mail_sent").performScrollToNode(hasTestTag("mail_sent_row_${postmaster.id}"))
        composeRule.onNodeWithTag("mail_sent_row_${postmaster.id}").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mail_sent").performScrollToNode(hasTestTag("mail_sent_row_${postmaster.id}"))
        composeRule
            .onNodeWithTag("mail_sent_instruction_${postmaster.id}", useUnmergedTree = true)
            .assertTextContains("You asked: tell him I got it")

        composeRule.onNodeWithTag("mail_sent").performScrollToNode(hasTestTag("mail_top_tabs"))
        composeRule.onNodeWithTag("mail_tab_mailbox").performClick()
        composeRule.waitForIdle()
        assertEquals(MailTab.Mailbox, selected)
    }

    @Test
    fun emptyAndErrorStates() {
        var state by mutableStateOf(MailSentUiState(loading = false))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailSentScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onToggle = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                )
            }
        }
        composeRule.onNodeWithTag("mail_sent_empty").assertExists()

        state = MailSentUiState(loading = false, error = "Biflok could not be reached. Check the connection and try again.")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mail_sent_error").assertExists()
        composeRule.onNodeWithText("Biflok could not be reached. Check the connection and try again.").assertExists()
    }
}
