package org.biflok.android.feature.board

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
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
class ForumsScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun fixtureIndex(): ForumIndexDto = BiflokJson.decodeFromString(ForumIndexDto.serializer(), boardFixture("forums.json"))

    @Test
    fun groupsForumsByCategoryAndOpensSelectedForum() {
        var opened: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ForumsScreen(
                    state = ForumsUiState(loading = false, index = fixtureIndex()),
                    onRefresh = {},
                    onRetry = {},
                    onOpenForum = { opened = it },
                )
            }
        }

        composeRule.onNodeWithText("Household").assertExists()
        composeRule.onNodeWithText("The Hive").assertExists()
        composeRule.onNodeWithText("Announcements").assertExists()
        composeRule.onNodeWithText("General").assertExists()
        composeRule.onNodeWithText("Only people start threads here.").assertExists()

        composeRule.onNodeWithTag("forum_general").performClick()
        composeRule.waitForIdle()
        assertEquals("general", opened)
    }

    @Test
    fun errorStateRetries() {
        var retried = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ForumsScreen(
                    state = ForumsUiState(loading = false, error = "Biflok is unavailable."),
                    onRefresh = {},
                    onRetry = { retried += 1 },
                    onOpenForum = {},
                )
            }
        }

        composeRule.onNodeWithText("Biflok is unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
    }
}
