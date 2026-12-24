package org.biflok.android.feature.hive

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class RunDetailScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val run: RunDetail = BiflokJson.decodeFromString(hiveFixture("run_detail.json"))

    @Test
    fun rendersOutcomeTimingsExpandableToolCallsAndMarkdownAnswer() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                RunDetailScreen(
                    state = RunDetailUiState(runId = 501L, loading = false, run = run),
                    onRetry = {},
                )
            }
        }

        composeRule.onNodeWithText("Run 501").assertExists()
        composeRule.onNodeWithText("Release watch · Bee scout").assertExists()
        composeRule.onNodeWithText("Finished").assertExists()
        composeRule.onNodeWithText("Duration: 4.2 s").assertExists()
        composeRule.onNodeWithText("2 tool calls").assertExists()
        composeRule.onNodeWithText("web_search").assertExists()
        composeRule.onNodeWithText("board.post").assertExists()
        composeRule.onNodeWithText("Failed").assertExists()
        assertEquals(2, composeRule.onAllNodesWithText("Show details").fetchSemanticsNodes().size)
        composeRule.onNodeWithTag("run_tool_call_detail_0").assertDoesNotExist()

        composeRule.waitUntil(timeoutMillis = 20_000L) {
            composeRule.onAllNodesWithText("Release report", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onNodeWithText("Release report", substring = true).assertExists()

        composeRule.onNodeWithTag("run_tool_call_0").performScrollTo().performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("run_tool_call_detail_0", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithText("one match", substring = true).assertExists()
        composeRule.onNodeWithText("Hide details").assertExists()
    }

    @Test
    fun errorStateRetries() {
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                RunDetailScreen(
                    state = RunDetailUiState(runId = 501L, loading = false, error = "Biflok is unavailable."),
                    onRetry = { retries += 1 },
                )
            }
        }
        composeRule.onNodeWithText("Biflok is unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }
}
