package org.biflok.android.feature.auth

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancel
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import mockwebserver3.MockResponse
import mockwebserver3.SocketEffect
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.TimeUnit

class SessionRepositoryTest {
    private lateinit var harness: AuthTestHarness

    @Before
    fun setUp() {
        harness = AuthTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun signInAdminCapturesCookieAndSessionRole() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")

            val result = harness.repository.signIn("${harness.serverUrl()}/", "hugo", "s3cret-pass")

            val success = result as SignInResult.Success
            assertEquals("hugo", success.user.username)
            assertEquals("admin", success.user.role)
            assertTrue(success.user.isAdmin)
            assertEquals(harness.serverUrl(), success.serverUrl)
            assertEquals(SessionState.SignedIn(success.user), harness.repository.state.value)

            val login = harness.server.takeRequest()
            assertEquals("POST", login.method)
            assertEquals("/admin/api/login", login.url.encodedPath)
            val body = BiflokJson.parseToJsonElement(checkNotNull(login.body).utf8()) as JsonObject
            assertEquals(JsonPrimitive("hugo"), body["username"])
            assertEquals(JsonPrimitive("s3cret-pass"), body["password"])

            val session = harness.server.takeRequest()
            assertEquals("GET", session.method)
            assertEquals("/admin/api/session", session.url.encodedPath)
            assertTrue(session.headers["Cookie"].orEmpty().contains("biflok_session=admin-token"))

            val api = harness.apiClient(harness.serverUrl())
            assertEquals(
                "admin-token",
                harness.cookieJar
                    .loadForRequest(api.apiBaseUrl)
                    .single()
                    .value,
            )
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
            assertFalse(harness.prefValuesContain("s3cret-pass"))
        }

    @Test
    fun signInClearsPersistedCookieWhenSessionCheckReturns500() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.server.enqueue(
                MockResponse
                    .Builder()
                    .code(500)
                    .addHeader("Content-Type", "application/json")
                    .body("""{"detail":"Database unavailable"}""")
                    .build(),
            )

            val result = harness.repository.signIn(harness.serverUrl(), "hugo", "s3cret-pass")

            assertEquals(SignInResult.Failure(ApiError.Server("Database unavailable")), result)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertNull(harness.cookieStore.load())
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
            assertTrue(harness.clearedCount.get() >= 1)
            assertFalse(harness.prefValuesContain("s3cret-pass"))
        }

    @Test
    fun signInClearsPersistedCookieWhenSessionCheckDropsConnection() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            repeat(2) {
                harness.server.enqueue(
                    MockResponse.Builder().onResponseStart(SocketEffect.CloseSocket()).build(),
                )
            }

            val result = harness.repository.signIn(harness.serverUrl(), "hugo", "s3cret-pass")

            assertEquals(SignInResult.Failure(ApiError.Offline), result)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertNull(harness.cookieStore.load())
            assertEquals(3, harness.server.requestCount)
            assertTrue(harness.clearedCount.get() >= 1)
            assertFalse(harness.prefValuesContain("s3cret-pass"))
        }

    @Test
    fun failedSignInClearsPreExistingPersistedSession() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")
            harness.repository.signIn(harness.serverUrl(), "hugo", "s3cret-pass")
            harness.server.takeRequest()
            harness.server.takeRequest()
            harness.enqueueJson(401, "login_unauthorized.json")

            val result = harness.repository.signIn(harness.serverUrl(), "hugo", "wrong-pass")

            assertEquals(SignInResult.Failure(ApiError.Unauthorized), result)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertNull(harness.cookieStore.load())
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
        }

    @Test
    fun restoreWithoutCookieIsSignedOutWithoutNetwork() =
        runBlocking {
            val result = harness.repository.restoreSession()

            assertEquals(Outcome.Err(ApiError.Unauthorized), result)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertEquals(0, harness.server.requestCount)
            assertNull(harness.cookieStore.load())
        }

    @Test
    fun restoreWithPersistedCookieReadsRoleFromSession() =
        runBlocking {
            harness.settings.setServerUrl(harness.serverUrl())
            harness.seedCookie("admin-token")
            harness.enqueueJson(200, "session_admin.json")

            val result = harness.repository.restoreSession()

            val user = (result as Outcome.Ok).value
            assertEquals("hugo", user.username)
            assertEquals("admin", user.role)
            assertTrue(user.isAdmin)
            assertEquals(SessionState.SignedIn(user), harness.repository.state.value)
            val request = harness.server.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/session", request.url.encodedPath)
            assertTrue(request.headers["Cookie"].orEmpty().contains("biflok_session=admin-token"))
        }

    @Test
    fun restoreWithPersistedCookieParsesViewerRole() =
        runBlocking {
            harness.settings.setServerUrl(harness.serverUrl())
            harness.seedCookie("viewer-token")
            harness.enqueueJson(200, "session_viewer.json")

            val result = harness.repository.restoreSession()

            val user = (result as Outcome.Ok).value
            assertEquals("ava", user.username)
            assertEquals("viewer", user.role)
            assertFalse(user.isAdmin)
            assertEquals(SessionState.SignedIn(user), harness.repository.state.value)
        }

    @Test
    fun restore401ClearsPersistedCookieAndKeepsPrefill() =
        runBlocking {
            harness.seedCookie("stale-token")
            harness.settings.setServerUrl(harness.serverUrl())
            harness.settings.setUsername("hugo")
            harness.enqueueJson(401, "session_unauthorized.json")

            val result = harness.repository.restoreSession()

            assertEquals(Outcome.Err(ApiError.Unauthorized), result)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertNull(harness.cookieStore.load())
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
            assertTrue(harness.clearedCount.get() >= 1)
        }

    @Test
    fun signInNonAdminParsesViewerRole() =
        runBlocking {
            harness.enqueueJson(200, "login_viewer.json", harness.sessionCookie("viewer-token"))
            harness.enqueueJson(200, "session_viewer.json")

            val result = harness.repository.signIn(harness.serverUrl(), "ava", "another-pass")

            val success = result as SignInResult.Success
            assertEquals("ava", success.user.username)
            assertEquals("viewer", success.user.role)
            assertFalse(success.user.isAdmin)
            assertEquals(SessionState.SignedIn(success.user), harness.repository.state.value)
            assertFalse(harness.prefValuesContain("another-pass"))
        }

    @Test
    fun signInMaps401AndKeepsPrefill() =
        runBlocking {
            harness.enqueueJson(401, "login_unauthorized.json")

            val result = harness.repository.signIn(harness.serverUrl(), "hugo", "wrong-pass")

            assertEquals(SignInResult.Failure(ApiError.Unauthorized), result)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertEquals(1, harness.server.requestCount)
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertFalse(harness.prefValuesContain("wrong-pass"))
        }

    @Test
    fun signInMaps422Validation() =
        runBlocking {
            harness.enqueueJson(422, "login_validation.json")

            val result = harness.repository.signIn(harness.serverUrl(), "hugo", "")

            assertEquals(
                SignInResult.Failure(ApiError.Validation("String should have at least 1 character")),
                result,
            )
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertEquals(1, harness.server.requestCount)
            assertEquals("hugo", harness.settings.username.first())
        }

    @Test
    fun invalidUrlIsRejectedBeforeAnyRequest() =
        runBlocking {
            val result = harness.repository.signIn("http://example.com", "hugo", "secret")

            assertTrue(result is SignInResult.InvalidUrl)
            assertEquals(0, harness.server.requestCount)
            assertEquals("https://biflok.example", harness.settings.serverUrl.first())
            assertEquals("", harness.settings.username.first())
        }

    @Test
    fun signOutCallsServerAndClearsLocalSessionButKeepsPrefill() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")
            harness.repository.signIn(harness.serverUrl(), "hugo", "s3cret-pass")
            harness.server.takeRequest()
            harness.server.takeRequest()
            harness.enqueueJson(200, "logout.json")

            val outcome = harness.repository.signOut()

            assertEquals(Outcome.Ok(Unit), outcome)
            val logout = harness.server.takeRequest()
            assertEquals("POST", logout.method)
            assertEquals("/admin/api/logout", logout.url.encodedPath)
            assertTrue(logout.headers["Cookie"].orEmpty().contains("biflok_session=admin-token"))
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
            assertTrue(harness.clearedCount.get() >= 1)
        }

    @Test
    fun signOutOfflineStillClearsLocalSession() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")
            harness.repository.signIn(harness.serverUrl(), "hugo", "s3cret-pass")
            harness.server.takeRequest()
            harness.server.takeRequest()
            harness.server.enqueue(
                MockResponse.Builder().onResponseStart(SocketEffect.CloseSocket()).build(),
            )

            val outcome = harness.repository.signOut()

            assertTrue(outcome is Outcome.Err)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
            assertTrue(harness.clearedCount.get() >= 1)
            assertEquals(3, harness.server.requestCount)
        }

    @Test
    fun unauthorizedFromAnyRequestClearsSessionAndKeepsPrefill() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")
            harness.repository.signIn(harness.serverUrl(), "hugo", "s3cret-pass")
            harness.server.takeRequest()
            harness.server.takeRequest()
            val observerScope = CoroutineScope(Dispatchers.Default + Job())
            val observer = harness.repository.observeSessionExpiry(observerScope)
            try {
                harness.enqueueJson(401, "session_unauthorized.json")
                val api = harness.apiClient(harness.serverUrl())
                val outcome =
                    api.outcome {
                        api.create(AuthApi::class.java).session()
                    }
                assertEquals(Outcome.Err(ApiError.Unauthorized), outcome)

                withTimeout(2_000) {
                    harness.repository.state.first { it is SessionState.SignedOut }
                }
                assertEquals(SessionState.SignedOut, harness.repository.state.value)
                assertTrue(harness.cookieJar.loadForRequest(api.apiBaseUrl).isEmpty())
                assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
                assertEquals("hugo", harness.settings.username.first())
            } finally {
                observer.cancel()
                observerScope.cancel()
            }
        }

    @Test
    fun cancellingSignInDuringSessionVerificationClearsCookieStoreAndState() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.server.enqueue(
                MockResponse
                    .Builder()
                    .code(200)
                    .addHeader("Content-Type", "application/json")
                    .body(authFixture("session_admin.json"))
                    .headersDelay(2, TimeUnit.SECONDS)
                    .build(),
            )

            val job =
                launch(Dispatchers.Default) {
                    try {
                        harness.repository.signIn(harness.serverUrl(), "hugo", "s3cret-pass")
                    } catch (_: Exception) {
                        // expected when cancelled mid-verification
                    }
                }
            withTimeout(15_000) {
                while (harness.server.requestCount < 2) {
                    delay(10)
                }
            }
            withTimeout(15_000) { job.cancelAndJoin() }

            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertNull(harness.cookieStore.load())
            assertTrue(harness.clearedCount.get() >= 1)
            assertFalse(harness.prefValuesContain("s3cret-pass"))
        }

    @Test
    fun signOutHangingLogoutTimesOutWithLocalSessionAlreadyCleared() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")
            harness.repository.signIn(harness.serverUrl(), "hugo", "s3cret-pass")
            harness.server.takeRequest()
            harness.server.takeRequest()
            harness.server.enqueue(
                MockResponse
                    .Builder()
                    .code(200)
                    .addHeader("Content-Type", "application/json")
                    .body(authFixture("logout.json"))
                    .headersDelay(2, TimeUnit.SECONDS)
                    .build(),
            )

            val outcome = withTimeout(15_000) { harness.repository.signOut() }

            assertTrue(outcome is Outcome.Err)
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertNull(harness.cookieStore.load())
            assertEquals(harness.serverUrl(), harness.settings.serverUrl.first())
            assertEquals("hugo", harness.settings.username.first())
            assertTrue(harness.clearedCount.get() >= 1)
        }

    @Test
    fun cancellingSignOutMidRequestStillClearsLocalSession() =
        runBlocking {
            harness.enqueueJson(200, "login_admin.json", harness.sessionCookie("admin-token"))
            harness.enqueueJson(200, "session_admin.json")
            harness.repository.signIn(harness.serverUrl(), "hugo", "s3cret-pass")
            harness.server.takeRequest()
            harness.server.takeRequest()
            harness.server.enqueue(
                MockResponse
                    .Builder()
                    .code(200)
                    .addHeader("Content-Type", "application/json")
                    .body(authFixture("logout.json"))
                    .headersDelay(2, TimeUnit.SECONDS)
                    .build(),
            )

            val job =
                launch(Dispatchers.Default) {
                    try {
                        harness.repository.signOut()
                    } catch (_: Exception) {
                        // expected when cancelled mid-request
                    }
                }
            withTimeout(15_000) {
                while (harness.server.requestCount < 3) {
                    delay(10)
                }
            }

            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertNull(harness.cookieStore.load())
            assertTrue(harness.clearedCount.get() >= 1)

            withTimeout(15_000) { job.cancelAndJoin() }
            assertEquals(SessionState.SignedOut, harness.repository.state.value)
            assertTrue(harness.cookieJar.loadForRequest(harness.apiClient(harness.serverUrl()).apiBaseUrl).isEmpty())
            assertNull(harness.cookieStore.load())
        }
}
