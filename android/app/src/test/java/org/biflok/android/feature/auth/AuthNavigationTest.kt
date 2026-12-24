package org.biflok.android.feature.auth

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextReplacement
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import kotlinx.coroutines.runBlocking
import org.biflok.android.BiflokAppContent
import org.biflok.android.core.testing.awaitMain
import org.biflok.android.core.ui.AppLockAuthenticator
import org.biflok.android.core.ui.AppLockResult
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
class AuthNavigationTest {
    @get:Rule
    val composeRule = createComposeRule()

    private lateinit var harness: AuthTestHarness
    private lateinit var viewModelStore: ViewModelStore
    private val authenticator =
        AppLockAuthenticator { callback -> callback(AppLockResult.Success) }

    @Before
    fun setUp() {
        harness = AuthTestHarness()
        harness.routeByPath()
        viewModelStore = ViewModelStore()
    }

    @After
    fun tearDown() {
        System.err.println("requests: ${harness.paths.toList()} session: ${harness.repository.state.value}")
        viewModelStore.clear()
        harness.close()
    }

    private fun authViewModel(repository: SessionRepository = harness.repository): AuthViewModel {
        val factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = AuthViewModel(repository, harness.settings) as T
            }
        return ViewModelProvider(viewModelStore, factory).get(AuthViewModel::class.java)
    }

    private fun showApp(
        viewModel: AuthViewModel,
        deepLink: String? = null,
        onDeepLinkConsumed: () -> Unit = {},
    ) {
        composeRule.setContent {
            BiflokAppContent(
                appLockEnabled = false,
                serverUrl = harness.serverUrl(),
                authenticator = authenticator,
                authViewModel = viewModel,
                deepLink = deepLink,
                onDeepLinkConsumed = onDeepLinkConsumed,
            )
        }
    }

    private fun awaitSignInScreen() {
        composeRule.awaitMain {
            composeRule.onAllNodesWithTag("sign_in_screen").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("sign_in_screen").assertExists()
    }

    private fun awaitText(text: String) {
        composeRule.awaitMain {
            composeRule.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.waitForIdle()
        composeRule.onNodeWithText(text).assertExists()
    }

    private fun awaitTag(tag: String) {
        composeRule.awaitMain {
            composeRule.onAllNodesWithTag(tag).fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.waitForIdle()
        composeRule.onNodeWithTag(tag).assertExists()
    }

    /** Saves the prefill first: the view model reads it once, when it is created. */
    private fun signInThroughUi(): AuthViewModel {
        harness.settings.let { settings ->
            runBlocking {
                settings.setServerUrl(harness.serverUrl())
                settings.setUsername("hugo")
            }
        }
        val viewModel = authViewModel()
        showApp(viewModel)
        awaitSignInScreen()
        awaitText(harness.serverUrl())
        awaitText("hugo")
        harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
        harness.enqueueJson(200, "session_admin.json")
        composeRule.onNodeWithTag("password_field").performTextReplacement("s3cret-pass")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("sign_in_button").performScrollTo().performClick()
        awaitTag("today_error")
        return viewModel
    }

    private fun triggerUnauthorized() {
        harness.enqueueJson(401, "session_unauthorized.json")
        val worker =
            Thread {
                runBlocking {
                    val api = harness.apiClient(harness.serverUrl())
                    api.outcome {
                        api.create(AuthApi::class.java).session()
                    }
                }
            }
        worker.start()
        worker.join()
    }

    @Test
    fun coldStartSignedOutShowsPrefilledSignInWithoutNetwork() =
        runBlocking {
            harness.settings.setServerUrl("http://localhost:5992")
            harness.settings.setUsername("hugo")
            val viewModel = authViewModel()

            showApp(viewModel)
            awaitSignInScreen()
            awaitText("http://localhost:5992")
            awaitText("hugo")

            assertEquals(0, harness.server.requestCount)
            assertNull(viewModel.uiState.value.signedIn)
            assertTrue(composeRule.onAllNodesWithText("Today").fetchSemanticsNodes().isEmpty())
            assertTrue(composeRule.onAllNodesWithContentDescription("Account menu").fetchSemanticsNodes().isEmpty())
        }

    @Test
    fun coldStartDeepLinkStaysOnSignInThenOpensFeatureAfterSignIn() {
        runBlocking {
            harness.settings.setServerUrl(harness.serverUrl())
            harness.settings.setUsername("hugo")
        }
        val viewModel = authViewModel()
        var consumed = 0
        showApp(viewModel, deepLink = "biflok://research/42", onDeepLinkConsumed = { consumed += 1 })
        awaitSignInScreen()
        awaitText(harness.serverUrl())
        awaitText("hugo")

        assertEquals(0, harness.server.requestCount)
        assertEquals(0, consumed)
        listOf("report_loading", "report_screen", "report_error").forEach { tag ->
            assertTrue(composeRule.onAllNodesWithTag(tag).fetchSemanticsNodes().isEmpty())
        }

        harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
        harness.enqueueJson(200, "session_admin.json")
        composeRule.onNodeWithTag("password_field").performTextReplacement("s3cret-pass")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("sign_in_button").performScrollTo().performClick()
        composeRule.awaitMain {
            listOf("report_loading", "report_screen", "report_error").any { tag ->
                composeRule.onAllNodesWithTag(tag).fetchSemanticsNodes().isNotEmpty()
            }
        }
        composeRule.waitForIdle()
        assertTrue(consumed >= 1)
        assertTrue(composeRule.onAllNodesWithTag("sign_in_screen").fetchSemanticsNodes().isEmpty())
    }

    @Test
    fun coldStartWithPersistedCookieRestoresIntoTodayWithRole() {
        runBlocking { harness.settings.setServerUrl(harness.serverUrl()) }
        harness.seedCookie("admin-token")
        harness.enqueueJson(200, "session_admin.json")
        val restoredRepository =
            SessionRepository(
                settings = harness.settings,
                cookieJar = harness.cookieJar,
                apiClientFor = harness::apiClient,
                sessionExpired = harness.sessionEvents.expired,
            )
        val viewModel = authViewModel(restoredRepository)

        showApp(viewModel)
        awaitTag("today_error")

        val request = harness.server.takeRequest()
        assertEquals("GET", request.method)
        assertEquals("/admin/api/session", request.url.encodedPath)
        val signedIn = viewModel.uiState.value.signedIn
        assertEquals("hugo", signedIn?.username)
        assertEquals("admin", signedIn?.role)
        composeRule.onNodeWithContentDescription("Account menu").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("hugo").assertExists()
        composeRule.onNodeWithText("admin").assertExists()
    }

    @Test
    fun unauthorizedReturnsToSignInWithPrefillAndMessage() {
        val viewModel = signInThroughUi()
        val restoredUser = viewModel.uiState.value.signedIn
        assertEquals("admin", restoredUser?.role)
        assertEquals("hugo", restoredUser?.username)

        triggerUnauthorized()
        awaitSignInScreen()
        awaitText("Sign in to continue.")
        awaitText(harness.serverUrl())
        awaitText("hugo")

        composeRule.onNodeWithText("s3cret-pass").assertDoesNotExist()
        val state = viewModel.uiState.value
        assertNull(state.signedIn)
        assertEquals("Sign in to continue.", state.error)
        assertEquals("", state.password)
        assertEquals(harness.serverUrl(), state.serverUrl)
        assertEquals("hugo", state.username)
        assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
        assertNull(runBlocking { harness.cookieStore.load() })
    }

    @Test
    fun signOutFromAccountMenuReturnsToPrefilledSignIn() {
        val viewModel = signInThroughUi()
        harness.enqueueJson(200, "logout.json")

        composeRule.onNodeWithContentDescription("Account menu").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Sign out").performClick()
        awaitSignInScreen()
        awaitText(harness.serverUrl())
        awaitText("hugo")

        composeRule.onNodeWithText("Sign in to continue.").assertDoesNotExist()
        val state = viewModel.uiState.value
        assertNull(state.signedIn)
        assertNull(state.error)
        assertEquals("", state.password)
        assertEquals(harness.serverUrl(), state.serverUrl)
        assertEquals("hugo", state.username)
        assertEquals(SessionState.SignedOut, harness.repository.state.value)
        assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
    }
}
