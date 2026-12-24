package org.biflok.android.core.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class SharedComponentsTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun avatarUrlResolutionAndAccentNames() {
        assertEquals(
            "https://biflok.example/avatars/bee.png",
            resolveAvatarUrl("/avatars/bee.png", "https://biflok.example/"),
        )
        assertEquals(
            "https://biflok.example/avatars/bee.png",
            resolveAvatarUrl("avatars/bee.png", "https://biflok.example"),
        )
        assertEquals("https://cdn.example/bee.png", resolveAvatarUrl("https://cdn.example/bee.png", null))
        assertEquals("https://biflok.example/avatars/bees/s2-01.webp", resolveAvatarUrl("s2-01", "https://biflok.example/"))
        assertNull(resolveAvatarUrl("/avatars/bee.png", null))
        assertNull(resolveAvatarUrl(null, "https://biflok.example"))
        assertEquals(beeAccentColor("honey"), beeAccentColor(null))
        assertEquals(beeAccentColor("teal"), beeAccentColor("#43C9BA"))
        assertEquals(beeAccentColor("honey"), beeAccentColor("#EAB353"))
    }

    @Test
    fun beeAvatarFallsBackToInitialWithLabel() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BeeAvatar(
                    name = "Bumble",
                    avatarUrl = null,
                    accent = "teal",
                    serverOrigin = "https://biflok.example",
                )
            }
        }
        composeRule.onNodeWithContentDescription("Bumble avatar").assertExists()
        composeRule.onNodeWithText("B", useUnmergedTree = true).assertExists()
    }

    @Test
    fun statePillRendersLabel() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                StatePill(label = "Working", tone = StatePillTone.Working)
            }
        }
        composeRule.onNodeWithText("Working").assertExists()
    }

    @Test
    fun emptyStateRunsAction() {
        var clicked = false
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                EmptyState(
                    title = "No bees yet",
                    message = "Nothing is running.",
                    actionLabel = "Refresh",
                    onAction = { clicked = true },
                )
            }
        }
        composeRule.onNodeWithText("No bees yet").assertExists()
        composeRule.onNodeWithText("Nothing is running.").assertExists()
        composeRule.onNodeWithText("Refresh").performClick()
        composeRule.waitForIdle()
        assertEquals(true, clicked)
    }

    @Test
    fun errorStateShowsMessageAndRetries() {
        var retried = false
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ErrorState(
                    message = "Could not load the hive.",
                    onRetry = { retried = true },
                )
            }
        }
        composeRule.onNodeWithText("Could not load the hive.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(true, retried)
    }

    @Test
    fun loadingListExposesLoadingSemantics() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                LoadingList(rows = 2)
            }
        }
        composeRule.onNodeWithContentDescription("Loading").assertExists()
        composeRule.onNodeWithContentDescription("Loading row 2").assertExists()
    }

    @Test
    fun markdownTextRendersMarkdown() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MarkdownText("# Hello hive\n\nSome **bold** text")
            }
        }
        composeRule.waitUntil(timeoutMillis = 20_000) {
            composeRule.onAllNodesWithText("Hello hive", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onNodeWithText("Hello hive", substring = true).assertExists()
    }

    @Test
    fun relativeTimeShowsRelativeAndTogglesAbsoluteOnTap() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                RelativeTime(
                    timestamp = "2026-12-16T14:29:00Z",
                    now = Instant.parse("2026-12-16T14:32:00Z"),
                )
            }
        }
        composeRule.onNodeWithText("3 min ago").assertExists().performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("2026", substring = true).assertExists()
        composeRule.onNodeWithText("3 min ago").assertDoesNotExist()
    }

    @Test
    fun confirmDialogFiresConfirmAndDismissCallbacks() {
        var confirmed = false
        var dismissed = false
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ConfirmDialog(
                    title = "Delete research?",
                    message = "This cannot be undone.",
                    confirmLabel = "Delete",
                    tone = ConfirmTone.Destructive,
                    onConfirm = { confirmed = true },
                    onDismiss = { dismissed = true },
                )
            }
        }
        composeRule.onNodeWithText("Delete research?").assertExists()
        composeRule.onNodeWithText("Delete").performClick()
        composeRule.waitForIdle()
        assertEquals(true, confirmed)
        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        assertEquals(true, dismissed)
    }

    @Test
    fun offlineBannerShowsMessageAndRunsCallbacks() {
        var wireGuard = false
        var retry = false
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                OfflineBanner(
                    visible = true,
                    onOpenWireGuard = { wireGuard = true },
                    onRetry = { retry = true },
                )
            }
        }
        composeRule.onNodeWithText(OFFLINE_BANNER_MESSAGE).assertExists()
        composeRule.onNodeWithText("Open WireGuard").performClick()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(true, wireGuard)
        assertEquals(true, retry)
    }

    @Test
    fun offlineBannerHiddenWhenNotVisible() {
        var visible by mutableStateOf(true)
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                OfflineBanner(
                    visible = visible,
                    onOpenWireGuard = {},
                    onRetry = {},
                )
            }
        }
        composeRule.onNodeWithText(OFFLINE_BANNER_MESSAGE).assertExists()
        visible = false
        composeRule.waitForIdle()
        composeRule.onNodeWithText(OFFLINE_BANNER_MESSAGE).assertDoesNotExist()
    }
}
