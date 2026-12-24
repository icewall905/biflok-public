package org.biflok.android.feature.today

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class TodayScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun readyState(): TodayUiState =
        TodayUiState(
            loading = false,
            greetingName = "Hugo",
            partOfDay = "evening",
            assistantName = "Biflok",
            desktop =
                TodaySection.Ready(
                    listOf(
                        DesktopSessionDto(
                            id = "session-1",
                            person = "hugo",
                            personName = "Hugo",
                            platform = "kde-wayland",
                            mode = "idle",
                            remoteAllowed = true,
                            controllable = true,
                        ),
                    ),
                ),
            reminders =
                TodaySection.Ready(
                    listOf(
                        UpcomingReminder(id = 42, message = "Call the dentist before noon.", dueAt = "2026-12-16T18:30:00Z"),
                    ),
                ),
            hive = TodaySection.Ready(HiveSummary(totalBees = 4, busy = 1, failed = 1, paused = false, runsToday = 9)),
            feed =
                TodaySection.Ready(
                    listOf(
                        FeedItem(
                            id = "research:42",
                            kind = "research_done",
                            title = "Research finished: heat pumps",
                            body = "The report on heat pump running costs is ready to read.",
                            at = "2026-12-16T14:29:00Z",
                            link = "biflok://research/42",
                        ),
                        FeedItem(
                            id = "board:reply:7",
                            kind = "board_reply",
                            title = "Scout replied on the board",
                            body = "Scout answered in the thread you started.",
                            at = "2026-12-16T14:10:00Z",
                            link = null,
                        ),
                    ),
                ),
        )

    @Test
    fun rendersAllCardsAndFeedItemsFromState() {
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                TodayScreen(state = readyState(), onRefresh = {}, onRetry = {}, onOpenDeepLink = {})
            }
        }
        composeRule.onNodeWithTag("today_screen").assertExists()
        composeRule.onNodeWithText("Good evening, Hugo").assertExists()
        composeRule.onNodeWithTag("today_quick_actions").assertExists()
        composeRule.onNodeWithContentDescription("4 bees · 1 busy · 1 need attention").assertExists()
        composeRule.onNodeWithTag("today_list").performScrollToNode(hasTestTag("card_reminders"))
        composeRule.onNodeWithText("Call the dentist before noon.").assertExists()
        composeRule.onNodeWithTag("today_list").performScrollToNode(hasTestTag("card_desktop"))
        composeRule.onNodeWithTag("card_desktop").assertExists()
        composeRule.onNodeWithText("kde-wayland · Phone control: allowed").assertExists()
        composeRule.onNodeWithTag("today_list").performScrollToNode(hasText("Research finished: heat pumps"))
        composeRule.onNodeWithText("Research finished: heat pumps").assertExists()
        composeRule.onNodeWithText("The report on heat pump running costs is ready to read.").assertExists()
    }

    @Test
    fun defaultAssistantNameIsShownOnceAndCustomNameGetsSuffix() {
        var state by mutableStateOf(readyState())
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                TodayScreen(state = state, onRefresh = {}, onRetry = {}, onOpenDeepLink = {})
            }
        }
        composeRule.onNodeWithText("Biflok").assertExists()
        composeRule.onNodeWithText("Biflok · Biflok").assertDoesNotExist()

        state = readyState().copy(assistantName = "Scout")
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Biflok · Scout").assertExists()
    }

    @Test
    fun tappingFeedItemEmitsDeepLink() {
        var opened: String? = null
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                TodayScreen(
                    state = readyState(),
                    onRefresh = {},
                    onRetry = {},
                    onOpenDeepLink = { opened = it },
                )
            }
        }

        composeRule.onNodeWithTag("today_list").performScrollToNode(hasTestTag("feed_item_research:42"))
        composeRule.onNodeWithTag("feed_item_research:42").performClick()
        composeRule.waitForIdle()
        assertEquals("biflok://research/42", opened)

        composeRule.onNodeWithTag("today_list").performScrollToNode(hasTestTag("feed_item_board:reply:7"))
        composeRule.onNodeWithTag("feed_item_board:reply:7").performClick()
        composeRule.waitForIdle()
        assertEquals("biflok://board/thread/7", opened)
    }

    @Test
    fun loadingStateShowsSkeleton() {
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                TodayScreen(state = TodayUiState(loading = true), onRefresh = {}, onRetry = {}, onOpenDeepLink = {})
            }
        }
        composeRule.onNodeWithTag("today_skeleton").assertExists()
    }

    @Test
    fun fatalErrorShowsErrorStateAndRetry() {
        var retries = 0
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                TodayScreen(
                    state = TodayUiState(loading = false, fatalError = "Biflok is unavailable."),
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onOpenDeepLink = {},
                )
            }
        }
        composeRule.onNodeWithTag("today_error").assertExists()
        composeRule.onNodeWithText("Biflok is unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }

    @Test
    fun emptyFeedShowsEmptyState() {
        var state by mutableStateOf(readyState().copy(feed = TodaySection.Ready(emptyList())))
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                TodayScreen(state = state, onRefresh = {}, onRetry = {}, onOpenDeepLink = {})
            }
        }
        composeRule.onNodeWithTag("today_list").performScrollToNode(hasTestTag("feed_empty"))
        composeRule.onNodeWithTag("feed_empty").assertExists()
        composeRule.onNodeWithText("Nothing new").assertExists()
    }

    @Test
    fun desktopNotFoundShowsInlineMessageWithRetry() {
        var retries = 0
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                TodayScreen(
                    state = readyState().copy(desktop = TodaySection.Failed("This is not available on your Biflok server yet.")),
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onOpenDeepLink = {},
                )
            }
        }
        composeRule.onNodeWithTag("today_list").performScrollToNode(hasTestTag("card_desktop"))
        composeRule.onNodeWithTag("desktop_error", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithText("This is not available on your Biflok server yet.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }
}
