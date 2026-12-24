package org.biflok.android.feature.auth

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import kotlinx.coroutines.withTimeout
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.util.concurrent.TimeUnit

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class AuthViewModelTest {
    private lateinit var harness: AuthTestHarness
    private lateinit var store: ViewModelStore

    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
        harness = AuthTestHarness()
        store = ViewModelStore()
    }

    @After
    fun tearDown() {
        store.clear()
        harness.close()
        Dispatchers.resetMain()
    }

    private fun viewModel(): AuthViewModel {
        val factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = AuthViewModel(harness.repository, harness.settings) as T
            }
        return ViewModelProvider(store, factory).get(AuthViewModel::class.java)
    }

    @Test
    fun signInSuccessClearsPasswordFromStateAndNeverPersistsIt() =
        runBlocking {
            val viewModel = viewModel()
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")

            viewModel.onServerUrlChange("  ${harness.serverUrl("LOCALHOST")}/  ")
            viewModel.onUsernameChange("hugo")
            viewModel.onPasswordChange("s3cret-pass")
            viewModel.togglePasswordVisibility()
            assertTrue(viewModel.uiState.value.showPassword)

            viewModel.signIn()

            val state =
                withTimeout(15_000) {
                    viewModel.uiState.first { it.signedIn != null }
                }
            assertEquals("hugo", state.signedIn?.username)
            assertEquals("admin", state.signedIn?.role)
            assertTrue(state.signedIn?.isAdmin == true)
            assertEquals("", state.password)
            assertNull(state.error)
            assertFalse(state.submitting)
            assertEquals(harness.serverUrl(), state.serverUrl)
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
            assertFalse(harness.prefValuesContain("s3cret-pass"))
        }

    @Test
    fun signInFailureMapsErrorAndKeepsPrefillWithoutPassword() =
        runBlocking {
            val viewModel = viewModel()
            harness.enqueueJson(401, "login_unauthorized.json")

            viewModel.onServerUrlChange(harness.serverUrl())
            viewModel.onUsernameChange("hugo")
            viewModel.onPasswordChange("wrong-pass")
            viewModel.signIn()

            val state =
                withTimeout(15_000) {
                    viewModel.uiState.first { it.error != null }
                }
            assertEquals("Invalid username or password.", state.error)
            assertNull(state.signedIn)
            assertFalse(state.submitting)
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
            assertFalse(harness.prefValuesContain("wrong-pass"))
        }

    @Test
    fun invalidUrlShowsValidationErrorWithoutRequest() =
        runBlocking {
            val viewModel = viewModel()
            viewModel.onServerUrlChange("ftp://biflok.example")
            viewModel.onUsernameChange("hugo")
            viewModel.onPasswordChange("s3cret-pass")
            viewModel.signIn()

            val state =
                withTimeout(15_000) {
                    viewModel.uiState.first { it.error != null }
                }
            assertTrue(state.error.orEmpty().contains("valid server URL"))
            assertEquals(0, harness.server.requestCount)
            assertFalse(harness.prefValuesContain("s3cret-pass"))
        }

    @Test
    fun signOutClearsSignedInPasswordAndKeepsPrefill() =
        runBlocking {
            val viewModel = viewModel()
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")
            viewModel.onServerUrlChange("${harness.serverUrl()}/")
            viewModel.onUsernameChange("hugo")
            viewModel.onPasswordChange("s3cret-pass")
            viewModel.signIn()
            withTimeout(15_000) {
                viewModel.uiState.first { it.signedIn != null }
            }
            viewModel.onPasswordChange("typed-again")
            harness.enqueueJson(200, "logout.json")

            viewModel.signOut()

            val state =
                withTimeout(15_000) {
                    viewModel.uiState.first { it.signedIn == null }
                }
            assertNull(state.error)
            assertEquals("", state.password)
            assertEquals(harness.serverUrl(), state.serverUrl)
            assertEquals("hugo", state.username)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
        }

    @Test
    fun unauthorizedMapsSignedInToSignedOutWithMessageAndKeepsPrefill() =
        runBlocking {
            val viewModel = viewModel()
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")
            viewModel.onServerUrlChange("${harness.serverUrl()}/")
            viewModel.onUsernameChange("hugo")
            viewModel.onPasswordChange("s3cret-pass")
            viewModel.signIn()
            withTimeout(15_000) {
                viewModel.uiState.first { it.signedIn != null }
            }
            viewModel.onPasswordChange("not-saved")
            harness.enqueueJson(401, "session_unauthorized.json")

            val api = harness.apiClient(harness.serverUrl())
            val outcome =
                api.outcome {
                    api.create(AuthApi::class.java).session()
                }
            assertEquals(Outcome.Err(ApiError.Unauthorized), outcome)

            val state =
                withTimeout(15_000) {
                    viewModel.uiState.first { it.signedIn == null }
                }
            assertEquals("Sign in to continue.", state.error)
            assertEquals("", state.password)
            assertEquals(harness.serverUrl(), state.serverUrl)
            assertEquals("hugo", state.username)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(api.apiBaseUrl).isEmpty())
        }

    @Test
    fun prefillLoadsSavedServerUrlAndUsername() =
        runBlocking {
            harness.settings.setServerUrl("http://localhost:5992")
            harness.settings.setUsername("hugo")
            val viewModel = viewModel()

            val state =
                withTimeout(15_000) {
                    viewModel.uiState.first {
                        it.serverUrl == "http://localhost:5992" && it.username == "hugo"
                    }
                }
            assertEquals("", state.password)
            assertEquals(0, harness.server.requestCount)
        }

    @Test
    fun signOutClearsUiAndLocalSessionImmediatelyWhileLogoutHangs() =
        runBlocking {
            val viewModel = viewModel()
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")
            viewModel.onServerUrlChange(harness.serverUrl())
            viewModel.onUsernameChange("hugo")
            viewModel.onPasswordChange("s3cret-pass")
            viewModel.signIn()
            withTimeout(15_000) {
                viewModel.uiState.first { it.signedIn != null }
            }
            viewModel.onPasswordChange("typed-again")
            harness.server.enqueue(
                mockwebserver3.MockResponse
                    .Builder()
                    .code(200)
                    .addHeader("Content-Type", "application/json")
                    .body(authFixture("logout.json"))
                    .headersDelay(2, TimeUnit.SECONDS)
                    .build(),
            )
            val requestsBeforeSignOut = harness.server.requestCount

            viewModel.signOut()

            val state = viewModel.uiState.value
            assertNull(state.signedIn)
            assertEquals("", state.password)
            assertNull(state.error)
            assertFalse(state.submitting)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertNull(harness.cookieStore.load())
            withTimeout(15_000) {
                while (harness.server.requestCount <= requestsBeforeSignOut) {
                    delay(10)
                }
            }
        }
}
