package org.biflok.android.core.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import org.biflok.android.core.nav.BiflokNavHost
import org.biflok.android.core.nav.ChatRoute
import org.biflok.android.core.net.ReachabilityState
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class OfflineBannerWiringTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun bannerShowsOnEveryScreenWhenNotOnlineAndCallsCallbacks() {
        var state by mutableStateOf(ReachabilityState.Unreachable)
        var wireGuardClicks = 0
        var retryClicks = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BiflokNavHost(
                    startDestination = ChatRoute,
                    reachabilityState = state,
                    onOpenWireGuard = { wireGuardClicks += 1 },
                    onRetryReachability = { retryClicks += 1 },
                )
            }
        }

        composeRule.onNodeWithText(OFFLINE_BANNER_MESSAGE).assertExists()
        composeRule.onNodeWithText("Open WireGuard").performClick()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, wireGuardClicks)
        assertEquals(1, retryClicks)

        composeRule.onNodeWithTag("chat_screen").assertExists()
        composeRule.onNodeWithText(OFFLINE_BANNER_MESSAGE).assertExists()

        state = ReachabilityState.Online
        composeRule.waitForIdle()
        composeRule.onNodeWithText(OFFLINE_BANNER_MESSAGE).assertDoesNotExist()
    }

    @Test
    fun offlineStateAlsoShowsBanner() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BiflokNavHost(
                    startDestination = ChatRoute,
                    reachabilityState = ReachabilityState.Offline,
                )
            }
        }
        composeRule.onNodeWithText(OFFLINE_BANNER_MESSAGE).assertExists()
    }
}
