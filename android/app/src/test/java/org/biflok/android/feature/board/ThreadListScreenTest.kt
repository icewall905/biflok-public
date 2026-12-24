package org.biflok.android.feature.board

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class ThreadListScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun opensThreadAndConfirmsNewThreadBeforePosting() {
        var openedThread: Int? = null
        var createdThread: Int? = null
        var createdArgs: List<String?>? = null
        var onCreatedResult: Int? = null
        val state =
            ThreadListUiState(
                forumSlug = "general",
                loading = false,
                forum = ForumDto(slug = "general", title = "General", description = "Anything household."),
                forums =
                    listOf(
                        ForumDto(slug = "general", title = "General"),
                        ForumDto(slug = "plans", title = "Plans"),
                    ),
                threads =
                    listOf(
                        BoardThreadSummaryDto(
                            id = 10,
                            topic = "Dinner at six",
                            postCount = 2,
                            replyCount = 1,
                            viewCount = 12,
                            createdAt = "2026-12-16T09:00:00Z",
                            lastPostAt = "2026-12-16T14:30:00Z",
                        ),
                    ),
                more = true,
                bees = listOf(BoardBeeDto(id = "researcher", name = "Researcher")),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ThreadListScreen(
                    state = state,
                    isAdmin = false,
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onOpenThread = { openedThread = it },
                    onCreateThread = { forum, topic, body, onCreated ->
                        createdArgs = listOf(forum, topic, body)
                        createdThread = 11
                        onCreated(11)
                    },
                    onDismissActionError = {},
                    onThreadCreated = { onCreatedResult = it },
                )
            }
        }

        composeRule.onNodeWithText("General").assertExists()
        composeRule.onNodeWithText("Dinner at six").assertExists()
        composeRule.onNodeWithTag("thread_10").performClick()
        composeRule.waitForIdle()
        assertEquals(10, openedThread)

        composeRule.onNodeWithTag("new_thread_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_topic").performTextInput("Trip")
        composeRule.onNodeWithTag("compose_body").performTextInput("Packing list?")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()

        composeRule.onNodeWithText("Post new thread?").assertExists()
        assertNull(createdThread)
        assertNull(createdArgs)

        composeRule.onNodeWithText("Post thread").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf("general", "Trip", "Packing list?"), createdArgs)
        assertEquals(11, createdThread)
        assertEquals(11, onCreatedResult)
        composeRule.onNodeWithTag("compose_sheet").assertDoesNotExist()
    }

    @Test
    fun lockedForumShowsNewThreadOnlyForAdmins() {
        val lockedState =
            ThreadListUiState(
                forumSlug = "lounge",
                loading = false,
                forum = ForumDto(slug = "lounge", title = "Bee lounge", locked = true),
                threads = listOf(BoardThreadSummaryDto(id = 10, topic = "Dinner at six")),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ThreadListScreen(
                    state = lockedState,
                    isAdmin = true,
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onOpenThread = {},
                    onCreateThread = { _, _, _, _ -> },
                    onDismissActionError = {},
                )
            }
        }
        composeRule.onNodeWithTag("new_thread_button").assertExists()
        composeRule.onNodeWithText("This board is locked. Admins can still start threads.").assertExists()
    }

    @Test
    fun lockedForumHidesNewThreadForNonAdmins() {
        val lockedState =
            ThreadListUiState(
                forumSlug = "lounge",
                loading = false,
                forum = ForumDto(slug = "lounge", title = "Bee lounge", locked = true),
                threads = listOf(BoardThreadSummaryDto(id = 10, topic = "Dinner at six")),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ThreadListScreen(
                    state = lockedState,
                    isAdmin = false,
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onOpenThread = {},
                    onCreateThread = { _, _, _, _ -> },
                    onDismissActionError = {},
                )
            }
        }
        composeRule.onNodeWithTag("new_thread_button").assertDoesNotExist()
        composeRule.onNodeWithText("This board is locked. Only admins can start threads.").assertExists()
    }

    @Test
    fun writeErrorKeepsNewThreadSheetOpen() {
        var attempted = false
        val state =
            ThreadListUiState(
                forumSlug = "general",
                loading = false,
                forum = ForumDto(slug = "general", title = "General"),
                actionError = "A post may be at most 2000 characters",
                threads = listOf(BoardThreadSummaryDto(id = 10, topic = "Dinner at six")),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ThreadListScreen(
                    state = state,
                    isAdmin = false,
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onOpenThread = {},
                    onCreateThread = { _, _, _, _ -> attempted = true },
                    onDismissActionError = {},
                )
            }
        }
        composeRule.onNodeWithTag("new_thread_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_topic").performTextInput("Trip")
        composeRule.onNodeWithTag("compose_body").performTextInput("Packing list?")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("compose_submit").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Post thread").performClick()
        composeRule.waitForIdle()

        assertTrue(attempted)
        composeRule.onNodeWithTag("compose_sheet").assertExists()
        composeRule.onNodeWithTag("compose_error").assertExists()
    }
}
