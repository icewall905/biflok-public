package org.biflok.android.feature.hive

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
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
@Config(sdk = [35])
class HiveScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val sampleBees =
        listOf(
            HiveBee(
                id = "scout",
                name = "Scout",
                role = "scout",
                tagline = "Keeps an eye on things",
                state = "running",
                text = "Checking releases",
                mood = "curious",
                nextRunAt = "2026-12-16T17:30:00Z",
                automations = 1,
            ),
            HiveBee(
                id = "pip",
                name = "Pip",
                role = "pet",
                kind = "pet",
                state = "needs_you",
                text = "Needs a nudge",
            ),
        )

    @Test
    fun adminPauseAllNeedsConfirmationBeforeSending() {
        val pauseCalls = mutableListOf<Boolean>()
        var confirmClicks = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                var state by
                    remember {
                        mutableStateOf(
                            HiveUiState(
                                loading = false,
                                isAdmin = true,
                                bees = sampleBees,
                            ),
                        )
                    }
                HiveScreen(
                    state = state,
                    isAdmin = true,
                    onRefresh = {},
                    onFilterChange = {},
                    onPauseAll = {
                        pauseCalls += it
                        confirmClicks += 1
                        state = state.copy(paused = it)
                    },
                    onBeeClick = {},
                )
            }
        }

        composeRule.onNodeWithText("Scout").assertExists()
        composeRule.onNodeWithText("Out working").assertExists()
        composeRule.onNodeWithText("Checking releases").assertExists()
        composeRule.onNodeWithText("Needs you").assertExists()
        composeRule.onNodeWithText("Needs a nudge").assertExists()

        composeRule.onNodeWithTag("pause_all_switch").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Pause all bees?").assertExists()
        assertTrue(pauseCalls.isEmpty())

        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Pause all bees?").assertDoesNotExist()
        assertTrue(pauseCalls.isEmpty())

        composeRule.onNodeWithTag("pause_all_switch").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Pause all").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(true), pauseCalls)
        composeRule
            .onNodeWithText(
                "Everything is paused. Running jobs finish, but nothing new starts until you resume.",
            ).assertExists()
    }

    @Test
    fun nonAdminHasNoPauseControl() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HiveScreen(
                    state = HiveUiState(loading = false, isAdmin = false, bees = sampleBees.take(1)),
                    isAdmin = false,
                    onRefresh = {},
                    onFilterChange = {},
                    onPauseAll = {},
                    onBeeClick = {},
                )
            }
        }
        composeRule.onNodeWithTag("pause_all_switch").assertDoesNotExist()
        composeRule.onNodeWithText("Pause all bees").assertDoesNotExist()
    }

    @Test
    fun filterChipsAndBeeClickCallbacksFire() {
        var selected: HiveFilter? = null
        var clicked: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HiveScreen(
                    state = HiveUiState(loading = false, isAdmin = true, bees = sampleBees),
                    isAdmin = true,
                    onRefresh = {},
                    onFilterChange = { selected = it },
                    onPauseAll = {},
                    onBeeClick = { clicked = it },
                )
            }
        }

        composeRule.onNodeWithTag("hive_filter_working").performClick()
        composeRule.waitForIdle()
        assertEquals(HiveFilter.Working, selected)
        composeRule.onNodeWithTag("hive_filter_pets").performClick()
        composeRule.waitForIdle()
        assertEquals(HiveFilter.Pets, selected)
        composeRule.onNodeWithTag("hive_filter_mine").performClick()
        composeRule.waitForIdle()
        assertEquals(HiveFilter.Mine, selected)

        composeRule.onNodeWithTag("bee_card_scout").performClick()
        composeRule.waitForIdle()
        assertEquals("scout", clicked)
    }

    @Test
    fun loadingErrorAndEmptyStatesRenderWithRetry() {
        var retries = 0
        var state by mutableStateOf(HiveUiState(loading = true, isAdmin = false))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HiveScreen(
                    state = state,
                    isAdmin = false,
                    onRefresh = { retries += 1 },
                    onFilterChange = {},
                    onPauseAll = {},
                    onBeeClick = {},
                )
            }
        }
        composeRule.onNodeWithContentDescription("Loading").assertExists()

        state = HiveUiState(loading = false, isAdmin = false, error = "Biflok is unavailable.")
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Biflok is unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)

        state = HiveUiState(loading = false, isAdmin = false, bees = emptyList())
        composeRule.waitForIdle()
        composeRule.onNodeWithText("No bees here yet").assertExists()
        composeRule.onNodeWithText("Refresh").performClick()
        composeRule.waitForIdle()
        assertEquals(2, retries)
    }

    @Test
    fun aQuietHiveSaysWhoLeavesNextAndTakeALookOpensTheAutomation() {
        var automation: Long? = null
        val soon =
            java.time.Instant
                .now()
                .plusSeconds(25 * 60 + 30)
                .toString()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HiveScreen(
                    state =
                        HiveUiState(
                            loading = false,
                            isAdmin = true,
                            bees =
                                listOf(
                                    HiveBee(
                                        id = "planner",
                                        name = "Planner",
                                        nextRunAt = soon,
                                        nextTitle = "Morning brief",
                                        automations = 1,
                                    ),
                                    HiveBee(
                                        id = "homelab",
                                        name = "Homelab",
                                        state = "needs_you",
                                        text = "Backup failed",
                                        automationId = 4,
                                    ),
                                ),
                        ),
                    isAdmin = true,
                    onRefresh = {},
                    onFilterChange = {},
                    onPauseAll = {},
                    onBeeClick = {},
                    onAutomationClick = { automation = it },
                )
            }
        }
        composeRule.onNodeWithText("Nobody is out right now. Planner leaves next for Morning brief, in 25 min.").assertExists()
        composeRule.onNodeWithText("Take a look").performClick()
        composeRule.waitForIdle()
        assertEquals(4L, automation)
    }
}
