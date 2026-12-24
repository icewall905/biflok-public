package org.biflok.android.feature.teams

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
class TeamsScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun teamsFixtureResponse(): TeamsResponse {
        val json = teamsFixture("teams.json")
        return BiflokJson.decodeFromString(TeamsResponse.serializer(), json)
    }

    @Test
    fun rendersTeamsWithMemberAvatarsAndOpensSelectedTeam() {
        var opened: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamsScreen(
                    state = TeamsUiState(loading = false, teams = teamsFixtureResponse().teams),
                    onRefresh = {},
                    onRetry = {},
                    onOpenTeam = { opened = it },
                    serverOrigin = "https://biflok.example",
                )
            }
        }

        composeRule.onNodeWithText("Teams").assertExists()
        composeRule.onNodeWithText("Research debate").assertExists()
        composeRule.onNodeWithText("Config review").assertExists()
        composeRule.onNodeWithText("Debate · 3 members · 2 rounds").assertExists()
        composeRule.onNodeWithText("Red team · 3 members · 2 rounds").assertExists()
        assertTrue(
            composeRule
                .onAllNodesWithContentDescription("Scout avatar")
                .fetchSemanticsNodes()
                .isNotEmpty(),
        )

        composeRule.onNodeWithTag("team_card_config-review").performClick()
        composeRule.waitForIdle()
        assertEquals("config-review", opened)
    }

    @Test
    fun loadingShowsSkeleton() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamsScreen(
                    state = TeamsUiState(loading = true),
                    onRefresh = {},
                    onRetry = {},
                    onOpenTeam = {},
                )
            }
        }

        composeRule.onNodeWithTag("teams_loading").assertExists()
    }

    @Test
    fun emptyStateRefreshes() {
        var refreshed = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamsScreen(
                    state = TeamsUiState(loading = false, teams = emptyList()),
                    onRefresh = { refreshed += 1 },
                    onRetry = {},
                    onOpenTeam = {},
                )
            }
        }

        composeRule.onNodeWithText("No teams yet").assertExists()
        composeRule.onNodeWithText("Refresh").performClick()
        composeRule.waitForIdle()
        assertEquals(1, refreshed)
    }

    @Test
    fun errorStateShowsMessageAndRetries() {
        var retried = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamsScreen(
                    state = TeamsUiState(loading = false, error = "Biflok is unavailable."),
                    onRefresh = {},
                    onRetry = { retried += 1 },
                    onOpenTeam = {},
                )
            }
        }

        composeRule.onNodeWithText("Could not load teams").assertExists()
        composeRule.onNodeWithText("Biflok is unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
    }
}
