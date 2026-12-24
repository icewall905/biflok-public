package org.biflok.android.feature.mailtriage

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class MailTriageOverviewScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun overview(): OverviewDto = BiflokJson.decodeFromString(OverviewDto.serializer(), mailTriageFixture("overview.json"))

    @Test
    fun rendersProfilesCountersAndAttention() {
        var openedItem: Long? = null
        var openedActivity = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageOverviewScreen(
                    state = MailTriageOverviewUiState(loading = false, overview = overview()),
                    onSelectRange = {},
                    onRefresh = {},
                    onRetry = {},
                    onOpenActivity = { openedActivity += 1 },
                    onOpenItem = { openedItem = it },
                )
            }
        }

        composeRule.onNodeWithText("Mail").assertExists()
        composeRule.onNodeWithText("Personal mail").assertExists()
        composeRule.onNodeWithText("Work mail").assertExists()
        composeRule.onNodeWithText("Active").assertExists()
        composeRule.onNodeWithText("Error").assertExists()
        composeRule.onNodeWithTag("mailtriage_profile_error_2").assertExists()

        composeRule.onNodeWithTag("mailtriage_overview").performScrollToNode(hasTestTag("mailtriage_open_activity"))
        composeRule.onNodeWithTag("mailtriage_open_activity").performClick()
        composeRule.waitForIdle()
        assertEquals(1, openedActivity)

        composeRule.onNodeWithTag("mailtriage_overview").performScrollToNode(hasTestTag("mailtriage_attention_9001"))
        composeRule.onNodeWithTag("mailtriage_attention_9001").assertExists().performClick()
        composeRule.waitForIdle()
        assertEquals(9001L, openedItem)
    }

    @Test
    fun rangeSelectorCallsBack() {
        var selected: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageOverviewScreen(
                    state = MailTriageOverviewUiState(loading = false, overview = overview()),
                    onSelectRange = { selected = it },
                    onRefresh = {},
                    onRetry = {},
                    onOpenActivity = {},
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_range_30d").performClick()
        composeRule.waitForIdle()
        assertEquals("30d", selected)
    }

    @Test
    fun loadingEmptyErrorAndRetry() {
        var state by mutableStateOf(MailTriageOverviewUiState(loading = true))
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageOverviewScreen(
                    state = state,
                    onSelectRange = {},
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onOpenActivity = {},
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_overview_loading").assertExists()

        state = MailTriageOverviewUiState(loading = false, overview = OverviewDto())
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Nothing here yet").assertExists()

        state = MailTriageOverviewUiState(loading = false, error = MAIL_TRIAGE_FORBIDDEN_MESSAGE)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_overview_error").assertExists()
        composeRule.onNodeWithText(MAIL_TRIAGE_FORBIDDEN_MESSAGE).assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }

    @Test
    fun countersShowSkipped() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageOverviewScreen(
                    state = MailTriageOverviewUiState(loading = false, overview = overview()),
                    onSelectRange = {},
                    onRefresh = {},
                    onRetry = {},
                    onOpenActivity = {},
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_overview").performScrollToNode(hasTestTag("mailtriage_counters"))
        composeRule.onNodeWithText("Skipped").assertExists()
        composeRule.onNodeWithText("7").assertExists()
    }

    @Test
    fun topSendersShowPercentImportant() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageOverviewScreen(
                    state = MailTriageOverviewUiState(loading = false, overview = overview()),
                    onSelectRange = {},
                    onRefresh = {},
                    onRetry = {},
                    onOpenActivity = {},
                )
            }
        }
        // The fixture's only sender has 0 important of 40.
        composeRule.onNodeWithTag("mailtriage_overview").performScrollToNode(hasText("news@shop.example"))
        composeRule.onNodeWithText("40 · 0%").assertExists()
        assertEquals("0%", importantShare(0, 40))
        assertEquals("25%", importantShare(5, 20))
        assertEquals("—", importantShare(0, 0))
    }

    @Test
    fun dryRunStatusShowsOneDryRunPill() {
        var state by
            mutableStateOf(
                MailTriageOverviewUiState(
                    loading = false,
                    overview =
                        OverviewDto(
                            profiles = listOf(OverviewProfileDto(id = 3, name = "Watched mail", status = "dry_run", dryRun = true)),
                        ),
                ),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageOverviewScreen(
                    state = state,
                    onSelectRange = {},
                    onRefresh = {},
                    onRetry = {},
                    onOpenActivity = {},
                )
            }
        }
        composeRule.onAllNodesWithText("Dry run").assertCountEquals(1)

        // Another status keeps its own pill and gets the extra Dry run one.
        state =
            state.copy(
                overview =
                    OverviewDto(
                        profiles = listOf(OverviewProfileDto(id = 4, name = "Paused watch", status = "paused", dryRun = true)),
                    ),
            )
        composeRule.waitForIdle()
        composeRule.onAllNodesWithText("Dry run").assertCountEquals(1)
        composeRule.onAllNodesWithText("Paused").assertCountEquals(1)
    }

    @Test
    fun staleErrorShowsInlineAndKeepsData() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageOverviewScreen(
                    state =
                        MailTriageOverviewUiState(
                            loading = false,
                            stale = true,
                            overview = overview(),
                            error = MAIL_TRIAGE_OFFLINE_MESSAGE,
                        ),
                    onSelectRange = {},
                    onRefresh = {},
                    onRetry = {},
                    onOpenActivity = {},
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_overview_inline_error").assertExists()
        composeRule.onNodeWithText("Personal mail").assertExists()
    }

    @Test
    fun topTabsRenderWithPostmasterSelectedAndCallBack() {
        var selected: MailTab? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageOverviewScreen(
                    state = MailTriageOverviewUiState(loading = false, overview = overview()),
                    onSelectRange = {},
                    onRefresh = {},
                    onRetry = {},
                    onOpenActivity = {},
                    onSelectTab = { selected = it },
                )
            }
        }
        // 04 §4.6: the Mail screen's top tabs, with this overview as the Postmaster tab.
        composeRule.onNodeWithTag("mail_top_tabs").assertExists()
        composeRule.onNodeWithTag("mail_tab_postmaster").assertExists()
        composeRule.onNodeWithTag("mail_tab_mailbox").assertExists()
        composeRule.onNodeWithTag("mail_tab_activity").assertExists()
        composeRule.onNodeWithTag("mail_tab_settings").assertExists()
        composeRule.onNodeWithTag("mail_tab_sent").assertExists().assertIsEnabled()

        composeRule.onNodeWithTag("mail_tab_mailbox").performClick()
        composeRule.waitForIdle()
        assertEquals(MailTab.Mailbox, selected)
    }
}
