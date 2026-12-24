package org.biflok.android.feature.automations

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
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
class AutomationsScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun listFixture(): AutomationsListResponse =
        BiflokJson.decodeFromString(
            AutomationsListResponse.serializer(),
            automationFixture("automations_list.json"),
        )

    @Test
    fun rendersRowsWithAvatarScheduleStatusAndOpensDetail() {
        var opened: String? = null
        val state =
            AutomationsUiState(
                loading = false,
                automations = sortAutomations(listFixture().automations),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AutomationsScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onAutomationClick = { opened = it },
                    serverUrl = "https://biflok.example",
                )
            }
        }

        composeRule.onNodeWithText("Automations").assertExists()
        composeRule.onNodeWithText("Release watch").assertExists()
        composeRule.onNodeWithText("Every day at 09:00").assertExists()
        composeRule.onNodeWithText("Active").assertExists()
        composeRule.onNodeWithText("Finished").assertExists()
        composeRule.onNodeWithText("Needs you").assertExists()
        composeRule.onNodeWithText("Never run").assertExists()
        assertTrue(
            composeRule
                .onAllNodesWithContentDescription("scout avatar")
                .fetchSemanticsNodes()
                .isNotEmpty(),
        )

        composeRule.onNodeWithTag("automation_card_11").performClick()
        composeRule.waitForIdle()
        assertEquals("11", opened)
    }

    @Test
    fun loadingEmptyAndErrorStatesWithRetry() {
        var state by mutableStateOf(AutomationsUiState(loading = true))
        var refreshes = 0
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AutomationsScreen(
                    state = state,
                    onRefresh = { refreshes += 1 },
                    onRetry = { retries += 1 },
                    onAutomationClick = {},
                )
            }
        }
        composeRule.onNodeWithTag("automations_loading").assertExists()

        state = AutomationsUiState(loading = false)
        composeRule.waitForIdle()
        composeRule.onNodeWithText("No automations yet").assertExists()
        composeRule.onNodeWithText("Refresh").performClick()
        composeRule.waitForIdle()
        assertEquals(1, refreshes)

        state = AutomationsUiState(loading = false, error = "Administrator access required")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("automations_error").assertExists()
        composeRule.onNodeWithText("Administrator access required").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }

    @Test
    fun refreshFailureShowsInlineErrorAndKeepsRows() {
        var retries = 0
        val state =
            AutomationsUiState(
                loading = false,
                stale = true,
                error = "Biflok could not be reached. Check the connection and try again.",
                automations = sortAutomations(listFixture().automations),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AutomationsScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onAutomationClick = {},
                )
            }
        }

        composeRule.onNodeWithTag("automations_inline_error").assertExists()
        composeRule.onNodeWithText("Release watch").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }
}
