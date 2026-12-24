package org.biflok.android.core.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.ViewModelStoreOwner
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

private class FakeAuthenticator(
    var result: AppLockResult,
) : AppLockAuthenticator {
    var calls: Int = 0
        private set

    override fun authenticate(onResult: (AppLockResult) -> Unit) {
        calls += 1
        onResult(result)
    }
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class AppLockGateTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun trackerLocksAfterFiveMinutesInBackground() {
        var now = 1_000L
        val tracker = AppLockTracker(nowMillis = { now })
        assertTrue(tracker.locked)

        tracker.unlock()
        assertFalse(tracker.locked)

        tracker.onStop()
        now += APP_LOCK_BACKGROUND_TIMEOUT_MS - 1
        tracker.onStart()
        assertFalse(tracker.locked)

        tracker.onStop()
        now += APP_LOCK_BACKGROUND_TIMEOUT_MS
        tracker.onStart()
        assertTrue(tracker.locked)
    }

    @Test
    fun disabledSettingShowsContentWithoutAuthenticating() {
        val authenticator = FakeAuthenticator(AppLockResult.Success)
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AppLockGate(
                    appLockEnabled = false,
                    authenticator = authenticator,
                    content = { Text("App content") },
                )
            }
        }
        composeRule.onNodeWithText("App content").assertExists()
        assertEquals(0, authenticator.calls)
    }

    @Test
    fun enabledGateUnlocksWithFakeAuthenticator() {
        val authenticator = FakeAuthenticator(AppLockResult.Success)
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AppLockGate(
                    appLockEnabled = true,
                    authenticator = authenticator,
                    content = { Text("App content") },
                )
            }
        }
        composeRule.waitForIdle()
        composeRule.onNodeWithText("App content").assertExists()
        assertEquals(1, authenticator.calls)
    }

    @Test
    fun unlockSurvivesRecreationAndRelocksAfterTimeout() {
        val viewModelOwner =
            object : ViewModelStoreOwner {
                override val viewModelStore = ViewModelStore()
            }
        val lifecycleOwner =
            object : LifecycleOwner {
                override val lifecycle: LifecycleRegistry = LifecycleRegistry(this)
            }
        lifecycleOwner.lifecycle.currentState = Lifecycle.State.RESUMED
        var now = 1_000L
        val authenticator = FakeAuthenticator(AppLockResult.Success)
        var gateVisible by mutableStateOf(true)
        composeRule.setContent {
            CompositionLocalProvider(LocalViewModelStoreOwner provides viewModelOwner) {
                BiflokTheme(dynamicColor = false) {
                    if (gateVisible) {
                        CompositionLocalProvider(LocalLifecycleOwner provides lifecycleOwner) {
                            AppLockGate(
                                appLockEnabled = true,
                                authenticator = authenticator,
                                nowMillis = { now },
                                content = { Text("App content") },
                            )
                        }
                    }
                }
            }
        }
        composeRule.waitForIdle()
        composeRule.onNodeWithText("App content").assertExists()
        assertEquals(1, authenticator.calls)

        // Simulate an Activity recreation: the composition is rebuilt but the ViewModelStore lives on.
        gateVisible = false
        composeRule.waitForIdle()
        gateVisible = true
        composeRule.waitForIdle()
        composeRule.onNodeWithText("App content").assertExists()
        assertEquals(1, authenticator.calls)

        authenticator.result = AppLockResult.Canceled
        lifecycleOwner.lifecycle.handleLifecycleEvent(Lifecycle.Event.ON_STOP)
        now += APP_LOCK_BACKGROUND_TIMEOUT_MS
        lifecycleOwner.lifecycle.handleLifecycleEvent(Lifecycle.Event.ON_START)
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Biflok is locked").assertExists()
        composeRule.onNodeWithText("App content").assertDoesNotExist()
        assertEquals(2, authenticator.calls)
        viewModelOwner.viewModelStore.clear()
    }

    @Test
    fun canceledAuthenticationStaysLockedAndAllowsRetry() {
        val authenticator = FakeAuthenticator(AppLockResult.Canceled)
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AppLockGate(
                    appLockEnabled = true,
                    authenticator = authenticator,
                    content = { Text("App content") },
                )
            }
        }
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Biflok is locked").assertExists()
        composeRule.onNodeWithText("App content").assertDoesNotExist()
        assertEquals(1, authenticator.calls)

        authenticator.result = AppLockResult.Success
        composeRule.onNodeWithText("Unlock").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("App content").assertExists()
        assertEquals(2, authenticator.calls)
    }

    @Test
    fun unavailableAuthenticatorExplainsAndAllowsRetry() {
        val authenticator = FakeAuthenticator(AppLockResult.Unavailable)
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AppLockGate(
                    appLockEnabled = true,
                    authenticator = authenticator,
                    content = { Text("App content") },
                )
            }
        }
        composeRule.waitUntil(timeoutMillis = 2_000) { authenticator.calls == 1 }
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Biflok is locked").assertExists()
        composeRule.onNodeWithText("Set up a screen lock or biometrics on this device to use app lock.").assertExists()
        composeRule.onNodeWithText("Unlock").performClick()
        composeRule.waitForIdle()
        assertEquals(2, authenticator.calls)
    }
}
