package org.biflok.android.feature.teams

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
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
class TeamDetailScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val team: TeamDto =
        BiflokJson.decodeFromString(TeamDto.serializer(), teamsFixture("team.json"))

    private val history: TeamHistoryResponse =
        BiflokJson.decodeFromString(TeamHistoryResponse.serializer(), teamsFixture("team_history.json"))

    @Test
    fun rendersTeamDescriptionMembersStancesAvatarsAndHistory() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamDetailScreen(
                    state =
                        TeamDetailUiState(
                            teamId = team.id,
                            loading = false,
                            team = team,
                            history = history.revisions,
                        ),
                    onRefresh = {},
                    onRetry = {},
                    onRetryAction = {},
                    onStartTeam = {},
                    serverOrigin = "https://biflok.example",
                )
            }
        }

        composeRule.onNodeWithText("Research debate").assertExists()
        composeRule.onNodeWithText("Debate · 2 rounds · 3 members").assertExists()
        composeRule.onNodeWithText("which case is stronger", substring = true).assertExists()
        composeRule.onNodeWithText("Scout · Side A").assertExists()
        composeRule.onNodeWithText("Verifier · Judge").assertExists()
        composeRule.onNodeWithText("argue for the strongest reading of the evidence", substring = true).assertExists()
        composeRule.onNodeWithText("Rev 2 · Updated").assertExists()
        composeRule.onNodeWithText("By Hugo · console").assertExists()
        composeRule.onNodeWithText("Sharpen the judge stance").assertExists()
        composeRule.onNodeWithText("Rev 1 · Seeded").assertExists()
        assertEquals(
            2,
            composeRule
                .onAllNodesWithContentDescription("Scout avatar")
                .fetchSemanticsNodes()
                .size,
        )
    }

    @Test
    fun askSheetRequiresConfirmationBeforeStarting() {
        val started = mutableListOf<String>()
        val question = "Should we replace the dishwasher now or wait until spring?"
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamDetailScreen(
                    state =
                        TeamDetailUiState(
                            teamId = team.id,
                            loading = false,
                            team = team,
                            history = emptyList(),
                        ),
                    onRefresh = {},
                    onRetry = {},
                    onRetryAction = {},
                    onStartTeam = { started += it },
                )
            }
        }

        composeRule.onNodeWithTag("team_ask_button").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("team_ask_sheet").assertExists()
        assertTrue(
            composeRule.onAllNodesWithText("Ask the team").fetchSemanticsNodes().size >= 2,
        )
        composeRule.onNodeWithTag("team_question_input").performTextInput(question)
        composeRule.waitForIdle()

        composeRule.onNodeWithTag("team_ask_start").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Start this team run?").assertExists()
        assertTrue(started.isEmpty())

        composeRule.onNodeWithText("Not yet").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Start this team run?").assertDoesNotExist()
        assertTrue(started.isEmpty())

        composeRule.onNodeWithTag("team_ask_start").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Start team run").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(question), started)
    }

    @Test
    fun errorStateRetries() {
        var retried = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamDetailScreen(
                    state = TeamDetailUiState(teamId = "missing", loading = false, error = "Biflok is unavailable."),
                    onRefresh = {},
                    onRetry = { retried += 1 },
                    onRetryAction = {},
                    onStartTeam = {},
                )
            }
        }

        composeRule.onNodeWithText("Could not load the team").assertExists()
        composeRule.onNodeWithText("Biflok is unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
    }

    @Test
    fun actionErrorShowsMessageAndRetries() {
        var retried = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamDetailScreen(
                    state =
                        TeamDetailUiState(
                            teamId = team.id,
                            loading = false,
                            team = team,
                            actionError = "Invalid request",
                        ),
                    onRefresh = {},
                    onRetry = {},
                    onRetryAction = { retried += 1 },
                    onStartTeam = {},
                )
            }
        }

        composeRule.onNodeWithText("Invalid request").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
    }
}
