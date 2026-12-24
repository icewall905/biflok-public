package org.biflok.android

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.fragment.app.FragmentActivity
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.runBlocking
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ReachabilityState
import org.biflok.android.core.testing.awaitMain
import org.biflok.android.core.ui.AppLockAuthenticator
import org.biflok.android.core.ui.AppLockResult
import org.biflok.android.core.ui.OFFLINE_BANNER_MESSAGE
import org.biflok.android.feature.auth.AuthTestHarness
import org.biflok.android.feature.auth.AuthViewModel
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class MainActivityWiringTest {
    @get:Rule
    val composeRule = createComposeRule()

    @get:Rule
    val testName = org.junit.rules.TestName()

    private lateinit var harness: AuthTestHarness
    private lateinit var viewModelStore: ViewModelStore

    @Before
    fun setUp() {
        harness = AuthTestHarness()
        harness.routeByPath()
        viewModelStore = ViewModelStore()
    }

    @After
    fun tearDown() {
        val name = testName.methodName
        System.err.println("$name: requests ${harness.paths.toList()} session ${harness.repository.state.value}")
        System.err.println("$name: http ${harness.httpLog.toList()}")
        viewModelStore.clear()
        harness.close()
    }

    private fun authViewModel(): AuthViewModel {
        val factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = AuthViewModel(harness.repository, harness.settings) as T
            }
        return ViewModelProvider(viewModelStore, factory).get(AuthViewModel::class.java)
    }

    private fun awaitSignInScreen() {
        composeRule.awaitMain {
            composeRule.onAllNodesWithTag("sign_in_screen").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("sign_in_screen").assertExists()
    }

    private class FakeAuthenticator : AppLockAuthenticator {
        var calls: Int = 0
            private set

        override fun authenticate(onResult: (AppLockResult) -> Unit) {
            calls += 1
            onResult(AppLockResult.Success)
        }
    }

    @Test
    fun mainActivitySupportsBiometricPromptHost() {
        assertTrue(FragmentActivity::class.java.isAssignableFrom(MainActivity::class.java))
    }

    @Test
    fun deepLinkIntentHelperExtractsOnlyBiflokViewUris() {
        val view = Intent(Intent.ACTION_VIEW, Uri.parse("biflok://research/42"))
        assertEquals("biflok://research/42", deepLinkFromIntent(view))

        val launcher = Intent(Intent.ACTION_MAIN)
        assertNull(deepLinkFromIntent(launcher))
        assertNull(deepLinkFromIntent(null))
        val external = Intent(Intent.ACTION_VIEW, Uri.parse("https://biflok.example/research/42"))
        assertNull(deepLinkFromIntent(external))
    }

    @Test
    fun deepLinkIsHeldUntilSignInAndNotConsumedWhileSignedOut() {
        val authenticator = FakeAuthenticator()
        val authViewModel = authViewModel()
        var consumed = false
        composeRule.setContent {
            BiflokAppContent(
                appLockEnabled = false,
                serverUrl = ApiClient.DEFAULT_SERVER_URL,
                authenticator = authenticator,
                authViewModel = authViewModel,
                deepLink = "biflok://research/42",
                onDeepLinkConsumed = { consumed = true },
            )
        }
        awaitSignInScreen()
        assertEquals(false, consumed)
        assertTrue(composeRule.onAllNodesWithTag("report_loading").fetchSemanticsNodes().isEmpty())
        assertTrue(composeRule.onAllNodesWithTag("report_screen").fetchSemanticsNodes().isEmpty())
        assertTrue(composeRule.onAllNodesWithTag("report_error").fetchSemanticsNodes().isEmpty())
    }

    @Test
    fun takeDeepLinkExtractsBiflokUriAndClearsIntentData() {
        val view = Intent(Intent.ACTION_VIEW, Uri.parse("biflok://research/42"))
        assertEquals("biflok://research/42", takeDeepLink(view))
        assertNull(view.data)
        assertNull(takeDeepLink(Intent(Intent.ACTION_MAIN)))
    }

    @Test
    fun pendingDeepLinkSurvivesRecreationAndClearsWhenConsumed() {
        val outState = Bundle()
        savePendingDeepLink(outState, "biflok://research/42")
        assertEquals("biflok://research/42", restorePendingDeepLink(outState))
        savePendingDeepLink(outState, null)
        assertNull(restorePendingDeepLink(outState))
        assertNull(restorePendingDeepLink(null))
    }

    @Test
    fun notificationPermissionIsNotRequestedWhileSignedOut() {
        val authenticator = FakeAuthenticator()
        val authViewModel = authViewModel()
        var requests = 0
        composeRule.setContent {
            BiflokAppContent(
                appLockEnabled = false,
                serverUrl = ApiClient.DEFAULT_SERVER_URL,
                authenticator = authenticator,
                authViewModel = authViewModel,
                notificationPermissionAsked = false,
                onRequestNotificationPermission = { requests += 1 },
            )
        }
        awaitSignInScreen()
        composeRule.waitForIdle()
        assertEquals(0, requests)
    }

    @Test
    fun notificationPermissionIsRequestedOnceWhenSignedInAndNotPreviouslyAsked() {
        runBlocking { harness.settings.setServerUrl(harness.serverUrl()) }
        harness.seedCookie("admin-token")
        harness.enqueueJson(200, "session_admin.json")
        val authenticator = FakeAuthenticator()
        val authViewModel = authViewModel()
        var requests = 0
        composeRule.setContent {
            BiflokAppContent(
                appLockEnabled = false,
                serverUrl = harness.serverUrl(),
                authenticator = authenticator,
                authViewModel = authViewModel,
                notificationPermissionAsked = false,
                onRequestNotificationPermission = { requests += 1 },
            )
        }
        try {
            composeRule.awaitMain { requests == 1 }
        } catch (timeout: androidx.compose.ui.test.ComposeTimeoutException) {
            throw AssertionError(
                "never asked: session ${harness.repository.state.value}, ui ${authViewModel.uiState.value.signedIn}, " +
                    "restoring ${authViewModel.restoring.value}, http ${harness.httpLog.toList()}",
                timeout,
            )
        }
        composeRule.waitForIdle()
        assertEquals(1, requests)
    }

    @Test
    fun notificationPermissionIsNotRequestedWhenAlreadyAsked() {
        runBlocking { harness.settings.setServerUrl(harness.serverUrl()) }
        harness.seedCookie("admin-token")
        harness.enqueueJson(200, "session_admin.json")
        val authenticator = FakeAuthenticator()
        val authViewModel = authViewModel()
        var requests = 0
        composeRule.setContent {
            BiflokAppContent(
                appLockEnabled = false,
                serverUrl = harness.serverUrl(),
                authenticator = authenticator,
                authViewModel = authViewModel,
                notificationPermissionAsked = true,
                onRequestNotificationPermission = { requests += 1 },
            )
        }
        composeRule.awaitMain {
            composeRule.onAllNodesWithTag("today_error").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.waitForIdle()
        assertEquals(0, requests)
    }

    @Test
    fun enabledLockGateWrapsNavShellAndUnlocksThroughAuthenticator() {
        val authenticator = FakeAuthenticator()
        val authViewModel = authViewModel()
        composeRule.setContent {
            BiflokAppContent(
                appLockEnabled = true,
                serverUrl = ApiClient.DEFAULT_SERVER_URL,
                authenticator = authenticator,
                authViewModel = authViewModel,
            )
        }
        awaitSignInScreen()
        assertEquals(1, authenticator.calls)
        assertEquals(0, harness.server.requestCount)
    }

    @Test
    fun appLockSettingIsLoadedBeforeAuthenticating() {
        val authenticator = FakeAuthenticator()
        val authViewModel = authViewModel()
        val storedSetting = MutableStateFlow<Boolean?>(null)
        val setting = storedSetting.filterNotNull()
        composeRule.setContent {
            AppLockSettingGate(appLockEnabled = setting) { appLockEnabled ->
                BiflokAppContent(
                    appLockEnabled = appLockEnabled,
                    serverUrl = ApiClient.DEFAULT_SERVER_URL,
                    authenticator = authenticator,
                    authViewModel = authViewModel,
                )
            }
        }
        composeRule.waitForIdle()
        assertEquals(0, authenticator.calls)
        assertTrue(composeRule.onAllNodesWithTag("sign_in_screen").fetchSemanticsNodes().isEmpty())

        storedSetting.value = false
        awaitSignInScreen()
        assertEquals(0, authenticator.calls)
    }

    @Test
    fun offlineBannerIsWiredFromReachabilityState() {
        val authenticator = FakeAuthenticator()
        val authViewModel = authViewModel()
        var wireGuardClicks = 0
        var retryClicks = 0
        composeRule.setContent {
            BiflokAppContent(
                appLockEnabled = false,
                serverUrl = ApiClient.DEFAULT_SERVER_URL,
                authenticator = authenticator,
                authViewModel = authViewModel,
                reachabilityState = ReachabilityState.Unreachable,
                onOpenWireGuard = { wireGuardClicks += 1 },
                onRetryReachability = { retryClicks += 1 },
            )
        }
        awaitSignInScreen()
        composeRule.onNodeWithText(OFFLINE_BANNER_MESSAGE).assertExists()
        composeRule.onNodeWithText("Open WireGuard").performClick()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, wireGuardClicks)
        assertEquals(1, retryClicks)
    }

    @Test
    fun disabledLockGateShowsNavShellWithoutAuthenticating() {
        val authenticator = FakeAuthenticator()
        val authViewModel = authViewModel()
        composeRule.setContent {
            BiflokAppContent(
                appLockEnabled = false,
                serverUrl = ApiClient.DEFAULT_SERVER_URL,
                authenticator = authenticator,
                authViewModel = authViewModel,
            )
        }
        awaitSignInScreen()
        assertEquals(0, authenticator.calls)
    }
}
