package org.biflok.android.feature.board

import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class ComposeSheetTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val bees =
        listOf(
            BoardBeeDto(id = "researcher", name = "Researcher", role = "worker"),
            BoardBeeDto(id = "bumble", name = "Bumble", role = "planner"),
        )

    @Test
    fun typingAtShowsSuggestionsAndSelectingInsertsMention() {
        var submittedForum: String? = "unset"
        var submittedTopic: String? = "unset"
        var submittedBody: String? = "unset"
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ComposeSheet(
                    title = "Reply",
                    bees = bees,
                    onDismiss = {},
                    onSubmit = { forum, topic, body ->
                        submittedForum = forum
                        submittedTopic = topic
                        submittedBody = body
                    },
                )
            }
        }

        composeRule.onNodeWithTag("compose_body").performTextInput("Ask @")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mention_suggestions").assertExists()
        composeRule.onNodeWithText("@Researcher").assertExists()
        composeRule.onNodeWithText("@Bumble").assertExists()

        composeRule.onNodeWithTag("mention_suggestion_researcher").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mention_suggestions").assertDoesNotExist()
        composeRule.onNodeWithTag("compose_body").assertTextContains("Ask @Researcher ")

        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()
        assertEquals(null, submittedForum)
        assertEquals(null, submittedTopic)
        assertEquals("Ask @Researcher", submittedBody)
    }

    @Test
    fun newThreadSheetRequiresTitleAndSendsSelectedForum() {
        var submittedForum: String? = null
        var submittedTopic: String? = null
        var submittedBody: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ComposeSheet(
                    title = "New thread",
                    bees = bees,
                    showTitleField = true,
                    forums =
                        listOf(
                            ForumDto(slug = "general", title = "General"),
                            ForumDto(slug = "plans", title = "Plans"),
                        ),
                    selectedForumSlug = "general",
                    onDismiss = {},
                    onSubmit = { forum, topic, body ->
                        submittedForum = forum
                        submittedTopic = topic
                        submittedBody = body
                    },
                )
            }
        }

        composeRule.onNodeWithTag("compose_body").performTextInput("Body")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()
        assertEquals(null, submittedBody)

        composeRule.onNodeWithTag("compose_forum").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Plans").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_topic").performTextInput("Trip")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()

        assertEquals("plans", submittedForum)
        assertEquals("Trip", submittedTopic)
        assertEquals("Body", submittedBody)
    }

    @Test
    fun rejectsBodiesLongerThanMaxBoardPost() {
        var submittedBody: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ComposeSheet(
                    title = "Reply",
                    bees = bees,
                    onDismiss = {},
                    onSubmit = { _, _, body -> submittedBody = body },
                )
            }
        }

        composeRule.onNodeWithTag("compose_body").performTextInput("x".repeat(MAX_BOARD_POST + 1))
        composeRule.waitForIdle()
        composeRule.onNodeWithText("a post may be at most $MAX_BOARD_POST characters", substring = true).assertExists()
        composeRule.onNodeWithTag("compose_submit").assertIsNotEnabled()
        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()
        assertNull(submittedBody)

        composeRule.onNodeWithTag("compose_body").performTextReplacement("short")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()
        assertEquals("short", submittedBody)
    }

    @Test
    fun unavailableSuggestionsAllowFreeTextMention() {
        var submittedBody: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ComposeSheet(
                    title = "Reply",
                    bees = emptyList(),
                    beesNotice = BEES_FORBIDDEN_NOTICE,
                    onDismiss = {},
                    onSubmit = { _, _, body -> submittedBody = body },
                )
            }
        }

        composeRule.onNodeWithTag("bees_unavailable").assertExists()
        composeRule.onNodeWithText(BEES_FORBIDDEN_NOTICE).assertExists()
        composeRule.onNodeWithTag("compose_body").performTextInput("Ask @Writer Bee to help")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mention_suggestions").assertDoesNotExist()
        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()
        assertEquals("Ask @Writer Bee to help", submittedBody)
    }
}
