package org.biflok.android.feature.research

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertHasNoClickAction
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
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

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class ReportScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun doneState() =
        ResearchReportUiState(
            reportId = 42,
            loading = false,
            report = ResearchFixtures.report().report,
            sources = ResearchFixtures.report().sources,
        )

    private fun runningState() =
        ResearchReportUiState(
            reportId = 45,
            loading = false,
            report = ResearchFixtures.runningReport().report,
            sources = ResearchFixtures.runningReport().sources,
        )

    @Test
    fun rendersMarkdownSummaryStatsAndNumberedSourcesThatOpenWebUrls() {
        val opened = mutableListOf<String>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchReportScreen(
                    state = doneState(),
                    onRetry = {},
                    onCancel = {},
                    onDelete = {},
                    onOpenSource = { opened += it },
                )
            }
        }

        composeRule.onNodeWithTag("report_title").assertExists()
        composeRule.onNodeWithText("Which heat pumps work best?").assertExists()
        composeRule.onNodeWithTag("report_body").assertExists()
        composeRule.waitUntil(timeoutMillis = 20_000) {
            composeRule
                .onAllNodesWithText("Heat pumps work well", substring = true, useUnmergedTree = true)
                .fetchSemanticsNodes()
                .isNotEmpty()
        }
        composeRule.onNodeWithText("Done").assertExists()
        composeRule.onNodeWithText("Depth: normal").assertExists()
        composeRule.onNodeWithText("2 of 3 sources used").assertExists()
        composeRule.onNodeWithText("1 unsupported claim removed").assertExists()
        composeRule.onNodeWithText("Heat pumps work well with a good installer.").assertExists()
        composeRule.onNodeWithText("Sources (2)").assertExists()
        composeRule.onNodeWithTag("source_1").assertExists()
        composeRule.onNodeWithTag("source_2").assertExists()
        composeRule.onNodeWithText("www.example.com").assertDoesNotExist()
        composeRule.onNodeWithText("example.com").assertExists()
        composeRule.onNodeWithText("example.org").assertExists()

        composeRule.onNodeWithTag("source_1").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("source_2").performClick()
        composeRule.waitForIdle()
        assertEquals(
            listOf("https://www.example.com/heat-pumps", "https://example.org/heat-pumps/two"),
            opened,
        )
        composeRule.onNodeWithTag("cancel_report_button").assertDoesNotExist()
        composeRule.onNodeWithTag("delete_report_button").assertExists()
    }

    @Test
    fun invalidSourceUrlIsNotClickable() {
        val opened = mutableListOf<String>()
        val base = doneState()
        val state =
            base.copy(
                sources =
                    listOf(
                        ResearchSourceDto(n = 3, url = "javascript:alert(1)", title = "Unsafe"),
                        ResearchSourceDto(n = 4, url = "/relative/path", title = "Relative"),
                    ),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchReportScreen(
                    state = state,
                    onRetry = {},
                    onCancel = {},
                    onDelete = {},
                    onOpenSource = { opened += it },
                )
            }
        }

        composeRule.onNodeWithTag("source_3").assertExists()
        composeRule.onNodeWithTag("source_3").assertHasNoClickAction()
        composeRule.onNodeWithTag("source_4").assertHasNoClickAction()
        composeRule.onNodeWithTag("source_3").performClick()
        composeRule.waitForIdle()
        assertTrue(opened.isEmpty())
    }

    @Test
    fun refreshButtonTriggersManualRefresh() {
        var refreshes = 0
        var state by mutableStateOf(runningState())
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchReportScreen(
                    state = state,
                    onRetry = {},
                    onCancel = {},
                    onDelete = {},
                    onRefresh = { refreshes += 1 },
                    onOpenSource = {},
                )
            }
        }

        state = runningState().copy(refreshing = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("report_refreshing").assertExists()
        composeRule.onNodeWithTag("report_refresh_button").assertIsDisplayed()

        state = runningState()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("report_refresh_button").performClick()
        composeRule.waitForIdle()
        assertEquals(1, refreshes)
    }

    @Test
    fun cancelAndDeleteAreGatedBehindConfirmationDialogs() {
        var cancels = 0
        var deletes = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchReportScreen(
                    state = runningState(),
                    onRetry = {},
                    onCancel = { cancels += 1 },
                    onDelete = { deletes += 1 },
                    onOpenSource = {},
                )
            }
        }

        composeRule.onNodeWithTag("cancel_report_button").assertIsDisplayed()
        composeRule.onNodeWithTag("delete_report_button").assertIsDisplayed()
        composeRule.onNodeWithText("The report appears here when it's written.").assertExists()

        composeRule.onNodeWithTag("delete_report_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Delete this report?").assertExists()
        assertEquals(0, deletes)
        composeRule.onNodeWithText("Keep report").performClick()
        composeRule.waitForIdle()
        assertEquals(0, deletes)
        composeRule.onNodeWithTag("delete_report_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Delete report").performClick()
        composeRule.waitForIdle()
        assertEquals(1, deletes)

        composeRule.onNodeWithTag("cancel_report_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Cancel this research?").assertExists()
        assertEquals(0, cancels)
        composeRule.onNodeWithText("Keep running").performClick()
        composeRule.waitForIdle()
        assertEquals(0, cancels)
        composeRule.onNodeWithTag("cancel_report_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Cancel research").performClick()
        composeRule.waitForIdle()
        assertEquals(1, cancels)
    }

    @Test
    fun loadedReportShowsRefreshErrorAndRetriesWithoutHidingContent() {
        var retried = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchReportScreen(
                    state = doneState().copy(error = "Biflok is unavailable."),
                    onRetry = { retried += 1 },
                    onCancel = {},
                    onDelete = {},
                    onOpenSource = {},
                )
            }
        }

        composeRule.onNodeWithTag("report_title").assertExists()
        composeRule.onNodeWithTag("report_refresh_error").assertIsDisplayed()
        composeRule.onNodeWithText("Biflok is unavailable.").assertIsDisplayed()
        composeRule.onNodeWithTag("report_retry_button").assertIsDisplayed()
        composeRule.onNodeWithTag("report_retry_button").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
    }

    @Test
    fun failedReportShowsErrorActionErrorAndLoadErrorRetries() {
        var state by
            mutableStateOf(
                ResearchReportUiState(
                    reportId = 44,
                    loading = false,
                    report = ResearchFixtures.failedReport().report,
                    sources = emptyList(),
                    actionError = "Not found.",
                ),
            )
        var retried = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ResearchReportScreen(
                    state = state,
                    onRetry = { retried += 1 },
                    onCancel = {},
                    onDelete = {},
                    onOpenSource = {},
                )
            }
        }

        composeRule.onNodeWithTag("report_failed_message").assertExists()
        composeRule.onNodeWithText("model_error:timeout").assertExists()
        composeRule.onNodeWithTag("report_action_error").assertExists()
        composeRule.onNodeWithText("Not found.").assertExists()
        composeRule.onNodeWithTag("cancel_report_button").assertDoesNotExist()
        composeRule.onNodeWithTag("source_1").assertDoesNotExist()

        state = ResearchReportUiState(reportId = 44, loading = false, error = "Biflok is unavailable.")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("report_error").assertExists()
        composeRule.onNodeWithText("Could not load the report").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
        assertTrue(composeRule.onAllNodesWithText("Biflok is unavailable.").fetchSemanticsNodes().isNotEmpty())
    }
}
