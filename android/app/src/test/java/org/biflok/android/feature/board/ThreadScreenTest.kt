package org.biflok.android.feature.board

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class ThreadScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun fixtureThread(): BoardThreadDto = BiflokJson.decodeFromString(BoardThreadDto.serializer(), boardFixture("thread.json"))

    private fun state() =
        ThreadUiState(
            threadId = 10,
            loading = false,
            thread = fixtureThread().thread,
            forum = fixtureThread().forum,
            posts = fixtureThread().posts,
            bees = listOf(BoardBeeDto(id = "researcher", name = "Researcher")),
        )

    @Test
    fun showsAuthorCardsMarkdownBodiesAndReactionsWithConfirm() {
        val reactions = mutableListOf<Pair<Int, String>>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ThreadScreen(
                    state = state(),
                    isAdmin = false,
                    onRefresh = {},
                    onRetry = {},
                    onReply = { _, _, _ -> },
                    onReact = { postId, emoji -> reactions += postId to emoji },
                    onHide = { _, _ -> },
                    onDismissActionError = {},
                )
            }
        }

        composeRule.onNodeWithText("Dinner at six").assertExists()
        composeRule.onNodeWithText("Hugo").assertExists()
        composeRule.onNodeWithText("Researcher").assertExists()
        composeRule.onNodeWithContentDescription("Hugo avatar").assertExists()
        composeRule.onNodeWithContentDescription("Researcher avatar").assertExists()
        composeRule.onNodeWithTag("post_101").assertExists()
        composeRule.onNodeWithTag("post_102").assertExists()
        composeRule.onNodeWithTag("hide_post_101").assertDoesNotExist()

        composeRule.onNodeWithContentDescription("React 👍, 2 so far").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("React with 👍?").assertExists()
        assertTrue(reactions.isEmpty())
        composeRule.onNodeWithText("React 👍").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(101 to "👍"), reactions)
    }

    @Test
    fun replyAndHideNeedConfirmationAndHideIsAdminOnly() {
        val replies = mutableListOf<Pair<String, Int?>>()
        val hides = mutableListOf<Int>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ThreadScreen(
                    state = state(),
                    isAdmin = true,
                    onRefresh = {},
                    onRetry = {},
                    onReply = { body, replyTo, onSent ->
                        replies += body to replyTo
                        onSent()
                    },
                    onReact = { _, _ -> },
                    onHide = { postId, _ -> hides += postId },
                    onDismissActionError = {},
                )
            }
        }

        composeRule.onNodeWithTag("hide_post_101").assertExists()
        composeRule.onNodeWithTag("hide_post_101").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Hide this post?").assertExists()
        assertTrue(hides.isEmpty())
        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        assertTrue(hides.isEmpty())

        composeRule.onNodeWithTag("hide_post_101").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Hide post").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(101), hides)

        composeRule.onNodeWithTag("reply_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_body").performTextInput("See you there")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Post reply?").assertExists()
        assertTrue(replies.isEmpty())
        composeRule.onNodeWithText("Post reply").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf("See you there" to null), replies)
    }

    @Test
    fun lockedThreadHidesReplyForNonAdmins() {
        val lockedState =
            state().let { current ->
                current.copy(thread = current.thread?.copy(locked = true))
            }
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ThreadScreen(
                    state = lockedState,
                    isAdmin = false,
                    onRefresh = {},
                    onRetry = {},
                    onReply = { _, _, _ -> },
                    onReact = { _, _ -> },
                    onHide = { _, _ -> },
                    onDismissActionError = {},
                )
            }
        }

        composeRule.onNodeWithTag("reply_button").assertDoesNotExist()
        composeRule.onNodeWithText("This thread is locked. Only admins can post in it.").assertExists()
    }

    @Test
    fun writeErrorKeepsReplySheetOpen() {
        val errorState = state().copy(actionError = "Biflok is unavailable.")
        var attempted = false
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ThreadScreen(
                    state = errorState,
                    isAdmin = false,
                    onRefresh = {},
                    onRetry = {},
                    onReply = { _, _, _ -> attempted = true },
                    onReact = { _, _ -> },
                    onHide = { _, _ -> },
                    onDismissActionError = {},
                )
            }
        }
        composeRule.onNodeWithTag("reply_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_body").performTextInput("See you there")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Post reply").performClick()
        composeRule.waitForIdle()

        assertTrue(attempted)
        composeRule.onNodeWithTag("compose_sheet").assertExists()
        composeRule.onNodeWithTag("compose_error").assertExists()
    }
}
