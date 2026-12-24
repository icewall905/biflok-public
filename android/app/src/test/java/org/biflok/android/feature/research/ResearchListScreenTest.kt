package org.biflok.android.feature.research

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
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
class ResearchListScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun rendersCardsWithStatusProgressRelativeTimeAndPaging() {
        val opened = mutableListOf<Int>()
        var loadMoreCalls = 0
        val page = ResearchFixtures.list()
        val recentInstant =
            java.time.Instant
                .now()
                .minusSeconds(180)
                .toString()
        val recent =
            page.reports.mapIndexed { index, report ->
                if (index == 0) {
                    report.copy(createdAt = recentInstant)
                } else {
                    report
                }
            }
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchListScreen(
                    state = ResearchListUiState(loading = false, reports = recent, more = true),
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = { loadMoreCalls += 1 },
                    onOpenReport = { opened += it },
                    onCreate = { _, _, _ -> },
                    onDismissActionError = {},
                )
            }
        }

        composeRule.onNodeWithText("Research").assertExists()
        composeRule.onNodeWithText("New research").assertExists()
        composeRule.onNodeWithTag("research_card_45").assertExists()
        composeRule.onNodeWithTag("research_progress_45").assertExists()
        composeRule.onNodeWithTag("research_progress_42").assertExists()
        composeRule.onNodeWithText("How do heat pumps perform in Danish winters?").assertExists()
        composeRule.onNodeWithText("Reading sources · deep").assertExists()
        composeRule.onNodeWithText("Done · normal · 2 sources").assertExists()
        composeRule.onNodeWithText("done").assertExists()
        composeRule.onNodeWithText("gathering").assertExists()
        composeRule.onNodeWithText("3 min ago").assertExists()

        composeRule.onNodeWithTag("load_more_button").performClick()
        composeRule.waitForIdle()
        assertEquals(1, loadMoreCalls)

        composeRule.onNodeWithTag("research_card_42").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(42), opened)
    }

    @Test
    fun showsLoadingEmptyAndErrorStatesWithRetry() {
        var state by
            mutableStateOf(
                ResearchListUiState(loading = false, reports = emptyList()),
            )
        var retried = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchListScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = { retried += 1 },
                    onLoadMore = {},
                    onOpenReport = {},
                    onCreate = { _, _, _ -> },
                    onDismissActionError = {},
                )
            }
        }

        composeRule.onNodeWithText("No reports yet").assertExists()

        state = ResearchListUiState(loading = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithContentDescription("Loading").assertExists()

        state = ResearchListUiState(loading = false, error = "Biflok is unavailable.")
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Could not load research").assertExists()
        composeRule.onNodeWithText("Biflok is unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
    }

    @Test
    fun newResearchSheetCollectsQuestionAndDepthAndOpensCreatedReport() {
        var createdQuestion: String? = null
        var createdDepth: String? = null
        val opened = mutableListOf<Int>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchListScreen(
                    state = ResearchListUiState(loading = false, reports = ResearchFixtures.list().reports),
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onOpenReport = { opened += it },
                    onCreate = { question, depth, onCreated ->
                        createdQuestion = question
                        createdDepth = depth
                        onCreated(46)
                    },
                    onDismissActionError = {},
                )
            }
        }

        composeRule.onNodeWithTag("new_research_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("new_research_sheet").assertExists()
        composeRule.onNodeWithText("How deep").assertExists()
        composeRule.onNodeWithText("Quick").assertExists()
        composeRule.onNodeWithText("Deep").assertExists()

        composeRule.onNodeWithTag("research_question").performTextInput("Which heat pumps work best in Danish winters?")
        composeRule.onNodeWithTag("research_depth_deep").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("research_submit").performClick()
        composeRule.waitForIdle()

        assertEquals("Which heat pumps work best in Danish winters?", createdQuestion)
        assertEquals("deep", createdDepth)
        assertEquals(listOf(46), opened)
        composeRule.onNodeWithTag("new_research_sheet").assertDoesNotExist()
    }

    @Test
    fun newResearchSheetShowsApiErrorAndStaysOpen() {
        var state by
            mutableStateOf(ResearchListUiState(loading = false, reports = emptyList()))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchListScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onOpenReport = {},
                    onCreate = { _, _, _ ->
                        state =
                            state.copy(
                                creating = false,
                                actionError = "You already have four unfinished research requests",
                            )
                    },
                    onDismissActionError = { state = state.copy(actionError = null) },
                )
            }
        }

        composeRule.onNodeWithText("No reports yet").assertExists()
        composeRule.onNodeWithTag("new_research_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("research_question").performTextInput("Another long question")
        composeRule.onNodeWithTag("research_submit").performClick()
        composeRule.waitForIdle()

        composeRule.onNodeWithTag("new_research_sheet").assertExists()
        composeRule.onNodeWithTag("research_sheet_error").assertExists()
        composeRule.onNodeWithText("You already have four unfinished research requests").assertExists()
    }

    @Test
    fun newResearchDraftAndOpenSheetSurviveStateRestoration() {
        val restorationTester = StateRestorationTester(composeRule)
        var createdQuestion: String? = null
        var createdDepth: String? = null
        val opened = mutableListOf<Int>()
        restorationTester.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchListScreen(
                    state = ResearchListUiState(loading = false, reports = ResearchFixtures.list().reports),
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onOpenReport = { opened += it },
                    onCreate = { question, depth, onCreated ->
                        createdQuestion = question
                        createdDepth = depth
                        onCreated(46)
                    },
                    onDismissActionError = {},
                )
            }
        }

        composeRule.onNodeWithTag("new_research_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("research_question").performTextInput("Which heat pumps work best in Danish winters?")
        composeRule.onNodeWithTag("research_depth_deep").performClick()
        composeRule.waitForIdle()

        restorationTester.emulateSavedInstanceStateRestore()
        composeRule.waitForIdle()

        composeRule.onNodeWithTag("new_research_sheet").assertExists()
        composeRule.onNodeWithTag("research_question").assertTextContains("Which heat pumps work best in Danish winters?", substring = true)
        composeRule.onNodeWithTag("research_submit").performClick()
        composeRule.waitForIdle()
        assertEquals("Which heat pumps work best in Danish winters?", createdQuestion)
        assertEquals("deep", createdDepth)
        assertEquals(listOf(46), opened)
    }

    @Test
    fun sheetDismissClearsErrorWithoutCallingCreate() {
        var state by
            mutableStateOf(ResearchListUiState(loading = false, reports = emptyList()))
        var createCalls = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchListScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onOpenReport = {},
                    onCreate = { _, _, _ -> createCalls += 1 },
                    onDismissActionError = { state = state.copy(actionError = null) },
                )
            }
        }

        composeRule.onNodeWithTag("new_research_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("research_cancel").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("new_research_sheet").assertDoesNotExist()
        assertEquals(0, createCalls)
        assertNull(state.actionError)
    }
}
