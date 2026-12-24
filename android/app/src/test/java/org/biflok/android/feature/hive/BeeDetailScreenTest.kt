package org.biflok.android.feature.hive

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class BeeDetailScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val bee =
        Bee(
            id = "scout",
            name = "Scout",
            role = "scout",
            tagline = "Keeps an eye on things",
            description = "Watches releases.",
            prompt = "You watch releases and report changes.",
            skills = listOf("release notes"),
            toolGrants = listOf("web.*", "board.read"),
            modelRole = "primary",
            rev = 2,
        )

    private val life =
        BeeLife(
            mood = "curious",
            interests = listOf("release notes"),
            story = "Watched releases since December.",
            journal =
                listOf(
                    BeeJournalEntry(
                        kind = "observation",
                        text = "A new minor release appeared.",
                        createdAt = "2026-12-16T17:05:03Z",
                        runId = 501L,
                    ),
                ),
        )

    private val runs =
        listOf(
            BeeRun(
                id = 501,
                automationId = 11,
                automationTitle = "Release watch",
                outcome = "success",
                summary = "Found **v2.1**.",
                startedAt = "2026-12-16T17:05:00Z",
                durationMs = 4200.5,
            ),
        )

    private val automations =
        listOf(
            AutomationSummary(
                id = 11,
                title = "Release watch",
                status = "active",
                trigger = AutomationTrigger(type = "schedule", rrule = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"),
                lastOutcome = "success",
                nextRunAt = "2026-12-17T08:00:00Z",
            ),
        )

    private val history =
        listOf(
            Revision(
                id = 42,
                rev = 2,
                op = "update",
                reason = "Tune schedule",
                createdAt = "2026-12-16T16:30:00Z",
            ),
        )

    @Test
    fun headerTabsRunsAndRunTap() {
        var openedRun: Long? = null
        var state by
            mutableStateOf(
                BeeDetailUiState(
                    beeId = "scout",
                    loading = false,
                    bee = bee,
                    life = life,
                    lifeLoaded = true,
                    runs = runs,
                    runsLoaded = true,
                ),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BeeDetailScreen(
                    state = state,
                    onTabSelected = { state = state.copy(selectedTab = it) },
                    onRetry = {},
                    onRetryTab = {},
                    onLoadMoreRuns = {},
                    onOpenRun = { openedRun = it },
                    onEditInConsole = {},
                )
            }
        }

        assertTrue(composeRule.onAllNodesWithText("Scout").fetchSemanticsNodes().isNotEmpty())
        composeRule.onNodeWithText("Keeps an eye on things").assertExists()
        composeRule.onNodeWithText("Mood: curious").assertExists()
        composeRule.onNodeWithText("Release watch").assertExists()
        composeRule.onNodeWithText("Finished").assertExists()
        composeRule.onNodeWithTag("bee_run_501").performClick()
        composeRule.waitForIdle()
        assertEquals(501L, openedRun)

        composeRule.onNodeWithTag("bee_tab_journal").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("A new minor release appeared.").assertExists()
        composeRule.onNodeWithText("Watched releases since December.").assertExists()

        state = state.copy(automations = automations, automationsLoaded = true)
        composeRule.onNodeWithTag("bee_tab_automations").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Every day at 09:00").assertExists()
        composeRule.onNodeWithText("Active").assertExists()
    }

    @Test
    fun aboutShowsInstructionToolsHistoryAndEditInConsole() {
        var edited = 0
        var state by
            mutableStateOf(
                BeeDetailUiState(
                    beeId = "scout",
                    loading = false,
                    bee = bee,
                    selectedTab = BeeTab.About,
                    history = history,
                    historyLoaded = true,
                ),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BeeDetailScreen(
                    state = state,
                    onTabSelected = { state = state.copy(selectedTab = it) },
                    onRetry = {},
                    onRetryTab = {},
                    onLoadMoreRuns = {},
                    onOpenRun = {},
                    onEditInConsole = { edited += 1 },
                )
            }
        }

        composeRule.onNodeWithText("You watch releases and report changes.").assertExists()
        composeRule.onNodeWithText("• web.*").assertExists()
        composeRule.onNodeWithText("Rev 2").assertExists()
        composeRule.onNodeWithTag("bee_edit_console").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(1, edited)
    }

    @Test
    fun loadingErrorEmptyAndTabRetryStates() {
        var retries = 0
        var state by mutableStateOf(BeeDetailUiState(beeId = "scout", loading = true))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BeeDetailScreen(
                    state = state,
                    onTabSelected = { state = state.copy(selectedTab = it) },
                    onRetry = { retries += 1 },
                    onRetryTab = { retries += 1 },
                    onLoadMoreRuns = {},
                    onOpenRun = {},
                    onEditInConsole = {},
                )
            }
        }
        composeRule.onNodeWithTag("bee_detail_loading").assertExists()

        state = BeeDetailUiState(beeId = "scout", loading = false, error = "Biflok is unavailable.")
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)

        state = BeeDetailUiState(beeId = "scout", loading = false, bee = bee, runsLoaded = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithText("No runs yet").assertExists()

        state =
            BeeDetailUiState(
                beeId = "scout",
                loading = false,
                bee = bee,
                runsLoaded = true,
                runsError = "Runs unavailable.",
            )
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Runs unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(2, retries)
    }
}
