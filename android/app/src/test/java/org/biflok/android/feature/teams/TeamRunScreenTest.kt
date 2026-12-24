package org.biflok.android.feature.teams

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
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
class TeamRunScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val team: TeamDto =
        BiflokJson.decodeFromString(TeamDto.serializer(), teamsFixture("team.json"))

    private val running: TeamRunResponse =
        BiflokJson.decodeFromString(TeamRunResponse.serializer(), teamsFixture("team_run_running.json"))

    private val done: TeamRunResponse =
        BiflokJson.decodeFromString(TeamRunResponse.serializer(), teamsFixture("team_run_done.json"))

    private val initialThread: TeamThreadDto =
        BiflokJson.decodeFromString(TeamThreadDto.serializer(), teamsFixture("team_thread_initial.json"))

    private val runningThread: TeamThreadDto =
        BiflokJson.decodeFromString(TeamThreadDto.serializer(), teamsFixture("team_thread_running.json"))

    private val doneThread: TeamThreadDto =
        BiflokJson.decodeFromString(TeamThreadDto.serializer(), teamsFixture("team_thread.json"))

    @Test
    fun runningShowsRoundMemberPostsAndCancelsOnlyAfterConfirmation() {
        var cancels = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamRunScreen(
                    state =
                        TeamRunUiState(
                            runId = 77L,
                            loading = false,
                            run = running.run,
                            team = team,
                            threadId = running.threadId,
                            posts = runningThread.posts,
                        ),
                    onRetry = {},
                    onRetryAction = {},
                    onCancelRun = { cancels += 1 },
                    serverOrigin = "https://biflok.example",
                )
            }
        }

        composeRule.onNodeWithText("Research debate · Debate").assertExists()
        composeRule
            .onNodeWithText("Should we replace the dishwasher now or wait until spring?")
            .assertExists()
        composeRule.onNodeWithText("Round 1 of 2").assertExists()
        composeRule.onNodeWithText("Scout").assertExists()
        composeRule.onNodeWithText("Side A").assertExists()
        composeRule.waitUntil(timeoutMillis = 20_000L) {
            composeRule
                .onAllNodesWithText("another repair", substring = true)
                .fetchSemanticsNodes()
                .isNotEmpty()
        }

        composeRule.onNodeWithTag("team_cancel_run").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Cancel this team run?").assertExists()
        assertEquals(0, cancels)

        composeRule.onNodeWithText("Keep running").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Cancel this team run?").assertDoesNotExist()
        assertEquals(0, cancels)

        composeRule.onNodeWithTag("team_cancel_run").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Cancel team run").performClick()
        composeRule.waitForIdle()
        assertEquals(1, cancels)
    }

    @Test
    fun doneShowsMarkdownAnswerDissentAndNoCancelButton() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamRunScreen(
                    state =
                        TeamRunUiState(
                            runId = 77L,
                            loading = false,
                            run = done.run,
                            team = team,
                            threadId = done.threadId,
                            posts = doneThread.posts,
                        ),
                    onRetry = {},
                    onRetryAction = {},
                    onCancelRun = {},
                    serverOrigin = "https://biflok.example",
                )
            }
        }

        composeRule.onNodeWithText("Done").assertExists()
        composeRule.onNodeWithText("The team's answer").assertExists()
        composeRule.onNodeWithText("Dissent").assertExists()
        composeRule.onNodeWithTag("team_cancel_run").assertDoesNotExist()
        composeRule.waitUntil(timeoutMillis = 20_000L) {
            composeRule
                .onAllNodesWithText("Replace it now", substring = true)
                .fetchSemanticsNodes()
                .isNotEmpty()
        }
        composeRule.waitUntil(timeoutMillis = 20_000L) {
            composeRule
                .onAllNodesWithText("Repair costs are rising", substring = true)
                .fetchSemanticsNodes()
                .isNotEmpty()
        }
        composeRule.onNodeWithText("Verifier notes that waiting could find a sale.").assertExists()
        composeRule.onNodeWithText("Scout").assertExists()
        composeRule.onNodeWithText("Verifier").assertExists()
    }

    @Test
    fun emptyTranscriptShowsWaitingCopy() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamRunScreen(
                    state =
                        TeamRunUiState(
                            runId = 77L,
                            loading = false,
                            run = running.run,
                            team = team,
                            threadId = running.threadId,
                            posts = initialThread.posts,
                        ),
                    onRetry = {},
                    onRetryAction = {},
                    onCancelRun = {},
                )
            }
        }

        composeRule.onNodeWithTag("team_transcript_empty").assertExists()
        composeRule.onNodeWithText("The first posts appear here in a moment.").assertExists()
    }

    @Test
    fun errorStateRetries() {
        var retried = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TeamRunScreen(
                    state = TeamRunUiState(runId = 77L, loading = false, error = "Biflok is unavailable."),
                    onRetry = { retried += 1 },
                    onRetryAction = {},
                    onCancelRun = {},
                )
            }
        }

        composeRule.onNodeWithText("Could not load the team run").assertExists()
        composeRule.onNodeWithText("Biflok is unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
        assertTrue(composeRule.onAllNodesWithText("Retry").fetchSemanticsNodes().isNotEmpty())
    }
}
