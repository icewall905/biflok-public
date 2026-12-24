package org.biflok.android.feature.mailtriage

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextReplacement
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
class MailTriageActivityScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun items(): List<ItemSummaryDto> =
        BiflokJson.decodeFromString(ItemsPageDto.serializer(), mailTriageFixture("items_page.json")).items

    @Test
    fun rendersRowsWithBadgesAndOpensItem() {
        var opened: Long? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageActivityScreen(
                    state = MailTriageActivityUiState(loading = false, items = items()),
                    onSelectDecision = {},
                    onSelectCategory = {},
                    onSearchChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenItem = { opened = it },
                )
            }
        }

        composeRule.onNodeWithText("Lunch on Friday?").assertExists()
        composeRule.onNodeWithText("Weekend deals").assertExists()
        composeRule.onNodeWithTag("mailtriage_item_decision_9001", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithText("Ada <ada@example.net>").assertExists()
        composeRule.onNodeWithText("Corrected", useUnmergedTree = true).assertExists()

        composeRule.onNodeWithTag("mailtriage_item_9001").performClick()
        composeRule.waitForIdle()
        assertEquals(9001L, opened)
    }

    @Test
    fun filtersSearchAndBackCallBack() {
        var decision: String? = "unset"
        var category: String? = "unset"
        var search = ""
        var back = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageActivityScreen(
                    state = MailTriageActivityUiState(loading = false, items = items()),
                    onSelectDecision = { decision = it },
                    onSelectCategory = { category = it },
                    onSearchChange = { search = it },
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenItem = {},
                    onBackToOverview = { back += 1 },
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_decision_important").performClick()
        composeRule.onNodeWithTag("mailtriage_category_marketing").performClick()
        composeRule.onNodeWithTag("mailtriage_back_to_overview").performClick()
        composeRule.onNodeWithTag("mailtriage_search").performTextReplacement("ada")
        composeRule.waitForIdle()
        assertEquals("important", decision)
        assertEquals("marketing", category)
        assertEquals("ada", search)
        assertEquals(1, back)
    }

    @Test
    fun loadingEmptyErrorAndRetry() {
        var state by mutableStateOf(MailTriageActivityUiState(loading = true))
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageActivityScreen(
                    state = state,
                    onSelectDecision = {},
                    onSelectCategory = {},
                    onSearchChange = {},
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onLoadMore = {},
                    onRetryLoadMore = {},
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_activity_loading").assertExists()

        state = MailTriageActivityUiState(loading = false, items = emptyList())
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Nothing handled yet").assertExists()

        state = MailTriageActivityUiState(loading = false, error = MAIL_TRIAGE_FORBIDDEN_MESSAGE)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_activity_error").assertExists()
        composeRule.onNodeWithText(MAIL_TRIAGE_FORBIDDEN_MESSAGE).assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }

    @Test
    fun categoryChipsStayWhenAFilteredSearchIsEmptyAndCanBeCleared() {
        var category: String? = "marketing"
        var state by mutableStateOf(
            MailTriageActivityUiState(loading = false, category = "marketing", items = emptyList(), search = "nothing"),
        )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageActivityScreen(
                    state = state,
                    onSelectDecision = {},
                    onSelectCategory = { category = it },
                    onSearchChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                )
            }
        }

        composeRule.onNodeWithText("No mail matches these filters.").assertExists()
        composeRule.onNodeWithTag("mailtriage_category_all").assertExists()
        composeRule.onNodeWithTag("mailtriage_category_marketing").assertExists()

        composeRule.onNodeWithTag("mailtriage_category_all").performClick()
        composeRule.waitForIdle()
        assertEquals(null, category)

        state = state.copy(category = null)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_category_all").assertExists()
    }

    @Test
    fun everyAgentCategoryHasAChip() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageActivityScreen(
                    state = MailTriageActivityUiState(loading = false, items = emptyList()),
                    onSelectDecision = {},
                    onSelectCategory = {},
                    onSearchChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                )
            }
        }
        MAIL_TRIAGE_CATEGORIES.forEach { category ->
            composeRule.onNodeWithTag("mailtriage_category_$category").assertExists()
        }
    }

    @Test
    fun filtersStayVisibleWhileLoadingAndOnFailure() {
        var state by mutableStateOf(MailTriageActivityUiState(loading = true, search = "ada", category = "marketing"))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageActivityScreen(
                    state = state,
                    onSelectDecision = {},
                    onSelectCategory = {},
                    onSearchChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                )
            }
        }
        // The new query is loading: the search field and the chips must not disappear.
        composeRule.onNodeWithTag("mailtriage_activity_loading").assertExists()
        composeRule.onNodeWithTag("mailtriage_search").assertExists()
        composeRule.onNodeWithTag("mailtriage_category_all").assertExists()
        composeRule.onNodeWithTag("mailtriage_category_marketing").assertExists()

        state = state.copy(loading = false, error = MAIL_TRIAGE_FORBIDDEN_MESSAGE)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_activity_error").assertExists()
        composeRule.onNodeWithTag("mailtriage_search").assertExists()
        composeRule.onNodeWithTag("mailtriage_category_all").assertExists()
    }

    @Test
    fun loadMoreErrorOffersRetry() {
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageActivityScreen(
                    state =
                        MailTriageActivityUiState(
                            loading = false,
                            items = items(),
                            nextCursor = "next",
                            loadMoreError = MAIL_TRIAGE_OFFLINE_MESSAGE,
                        ),
                    onSelectDecision = {},
                    onSelectCategory = {},
                    onSearchChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = { retries += 1 },
                )
            }
        }
        // The retry row sits below the long list, so scroll the list to it first.
        composeRule.onNodeWithTag("mailtriage_activity").performScrollToNode(hasTestTag("mailtriage_activity_load_more_retry"))
        composeRule.onNodeWithTag("mailtriage_activity_load_more_error").assertExists()
        composeRule.onNodeWithTag("mailtriage_activity_load_more_retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }
}
