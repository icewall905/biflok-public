package org.biflok.android.core.net

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import app.cash.turbine.test
import com.google.crypto.tink.Aead
import com.google.crypto.tink.KeysetHandle
import com.google.crypto.tink.RegistryConfiguration
import com.google.crypto.tink.aead.AeadConfig
import com.google.crypto.tink.aead.AeadKeyTemplates
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.logging.HttpLoggingInterceptor
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import retrofit2.http.GET
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.util.concurrent.TimeUnit

class ApiClientTest {
    private lateinit var server: MockWebServer

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        server.close()
    }

    private fun client(
        cookieJar: CookieJar = NoopCookieJar,
        events: SessionEvents = SessionEvents(),
        enableLogging: Boolean = false,
        logger: HttpLoggingInterceptor.Logger? = null,
        retryDelayMillis: Long = ReadRetryInterceptor.DEFAULT_RETRY_DELAY_MILLIS,
    ): ApiClient =
        ApiClient(
            serverUrl = server.url("/").toString(),
            cookieJar = cookieJar,
            sessionEvents = events,
            enableLogging = enableLogging,
            loggingLogger = logger,
            retryDelayMillis = retryDelayMillis,
        )

    @Test
    fun emitsSessionExpiredOn401() =
        runBlocking {
            server.enqueue(
                MockResponse
                    .Builder()
                    .code(401)
                    .body("""{"detail":"Sign in to continue"}""")
                    .build(),
            )
            val events = SessionEvents()
            val api = client(events = events)
            val request = Request.Builder().url(api.apiUrl("session")).build()

            api.sessionExpired.test {
                val code =
                    withContext(Dispatchers.IO) {
                        api.okHttpClient
                            .newCall(request)
                            .execute()
                            .use { it.code }
                    }
                assertEquals(401, code)
                awaitItem()
            }
        }

    @Test
    fun sessionCookieJarClearsPersistedCookieOn401() =
        runBlocking {
            val directory = Files.createTempDirectory("biflok-api-client-cookie-test").toFile()
            val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
            try {
                val dataStore: DataStore<Preferences> =
                    PreferenceDataStoreFactory.create(
                        scope = scope,
                        produceFile = { File(directory, "cookies.preferences_pb") },
                    )
                AeadConfig.register()
                val aead: Aead =
                    KeysetHandle
                        .generateNew(AeadKeyTemplates.AES256_GCM)
                        .getPrimitive(RegistryConfiguration.get(), Aead::class.java)
                val store = SecureCookieStore(dataStore, TinkCookieCipher.fromAead(aead))
                val jar = SessionCookieJar(store)

                val events = SessionEvents()
                val api = client(cookieJar = jar, events = events)
                val loginUrl = api.apiUrl("login")
                val cookie =
                    Cookie
                        .Builder()
                        .name(SessionCookieJar.SESSION_COOKIE_NAME)
                        .value("persisted-session-token")
                        .domain(loginUrl.host)
                        .path("/admin/api")
                        .expiresAt(System.currentTimeMillis() + 60_000)
                        .build()
                jar.saveFromResponse(loginUrl, listOf(cookie))
                assertNotNull(store.readEncrypted())
                assertEquals(
                    "persisted-session-token",
                    jar.loadForRequest(api.apiUrl("session")).single().value,
                )

                server.enqueue(
                    MockResponse
                        .Builder()
                        .code(401)
                        .body("""{"detail":"Sign in to continue"}""")
                        .build(),
                )
                val request = Request.Builder().url(api.apiUrl("session")).build()

                api.sessionExpired.test {
                    val code =
                        withContext(Dispatchers.IO) {
                            api.okHttpClient
                                .newCall(request)
                                .execute()
                                .use { it.code }
                        }
                    assertEquals(401, code)
                    awaitItem()
                }

                assertTrue(jar.loadForRequest(api.apiUrl("session")).isEmpty())
                assertNull(store.readEncrypted())
                assertTrue(
                    SessionCookieJar(store)
                        .loadForRequest(api.apiUrl("session"))
                        .isEmpty(),
                )
            } finally {
                scope.cancel()
                directory.deleteRecursively()
            }
        }

    @Test
    fun readRetriesOnceOnConnectionDropAfterDelay() {
        server.enqueue(
            MockResponse.Builder().onResponseStart(mockwebserver3.SocketEffect.CloseSocket()).build(),
        )
        server.enqueue(
            MockResponse
                .Builder()
                .code(200)
                .body("""{"ok":true}""")
                .build(),
        )
        val api = client()
        val request =
            Request
                .Builder()
                .url(api.apiUrl("session"))
                .get()
                .build()

        val started = System.nanoTime()
        val code =
            api.okHttpClient
                .newCall(request)
                .execute()
                .use { it.code }
        val elapsedMillis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)

        assertEquals(200, code)
        assertEquals(2, server.requestCount)
        assertTrue("Expected retry delay >= 350ms, was ${elapsedMillis}ms", elapsedMillis >= 350)
    }

    @Test
    fun readRetriesOnlyOnce() {
        repeat(2) {
            server.enqueue(
                MockResponse.Builder().onResponseStart(mockwebserver3.SocketEffect.CloseSocket()).build(),
            )
        }
        val api = client(retryDelayMillis = 1)
        val request =
            Request
                .Builder()
                .url(api.apiUrl("session"))
                .get()
                .build()

        var failed = false
        try {
            api.okHttpClient
                .newCall(request)
                .execute()
                .close()
        } catch (_: IOException) {
            failed = true
        }

        assertTrue(failed)
        assertEquals(2, server.requestCount)
    }

    @Test
    fun writeIsNeverRetried() {
        server.enqueue(
            MockResponse.Builder().onResponseStart(mockwebserver3.SocketEffect.CloseSocket()).build(),
        )
        server.enqueue(
            MockResponse
                .Builder()
                .code(200)
                .body("""{"ok":true}""")
                .build(),
        )
        val api = client()
        val body = """{"username":"a"}""".toRequestBody("application/json".toMediaType())
        val request =
            Request
                .Builder()
                .url(api.apiUrl("login"))
                .post(body)
                .build()

        var failed = false
        try {
            api.okHttpClient
                .newCall(request)
                .execute()
                .close()
        } catch (_: IOException) {
            failed = true
        }

        assertTrue(failed)
        assertEquals(1, server.requestCount)
    }

    @Test
    fun loggingRedactsCookiesAndNeverLogsBody() {
        server.enqueue(
            MockResponse
                .Builder()
                .code(200)
                .addHeader("Set-Cookie", "server_cookie=set-cookie-secret; Path=/")
                .body("""{"secret":"response-body-secret"}""")
                .build(),
        )
        val logs = mutableListOf<String>()
        val logger =
            HttpLoggingInterceptor.Logger { message ->
                logs.add(message)
            }
        val cookie =
            Cookie
                .Builder()
                .name(SessionCookieJar.SESSION_COOKIE_NAME)
                .value("request-cookie-secret")
                .domain("localhost")
                .path("/")
                .build()
        val jar =
            object : CookieJar {
                override fun saveFromResponse(
                    url: HttpUrl,
                    cookies: List<Cookie>,
                ) = Unit

                override fun loadForRequest(url: HttpUrl): List<Cookie> = listOf(cookie)
            }
        val api = client(cookieJar = jar, enableLogging = true, logger = logger)
        val body = """{"password":"request-body-secret"}""".toRequestBody("application/json".toMediaType())
        val request =
            Request
                .Builder()
                .url(api.apiUrl("login"))
                .post(body)
                .build()

        api.okHttpClient.newCall(request).execute().use { response ->
            assertEquals(200, response.code)
            response.body.string()
        }

        val allLogs = logs.joinToString("\n")
        assertFalse(allLogs.contains("request-cookie-secret"))
        assertFalse(allLogs.contains("set-cookie-secret"))
        assertFalse(allLogs.contains("request-body-secret"))
        assertFalse(allLogs.contains("response-body-secret"))
        assertTrue("Logs were:\n$allLogs", allLogs.contains("Cookie"))
        assertTrue("Logs were:\n$allLogs", allLogs.contains("Set-Cookie"))
        assertTrue("Logs were:\n$allLogs", allLogs.contains("██"))
    }

    @Test
    fun outcomeMapsHttpErrorToApiError() =
        runBlocking {
            server.enqueue(
                MockResponse
                    .Builder()
                    .code(403)
                    .body("""{"detail":"Nope"}""")
                    .build(),
            )
            val api = client()
            val service = api.create(TestApi::class.java)
            val result = api.outcome { service.session() }
            assertEquals(Outcome.Err(ApiError.Forbidden("Nope")), result)
        }

    @Test
    fun outcomeMapsNetworkErrorToOffline() =
        runBlocking {
            server.close()
            val api = client()
            val service = api.create(TestApi::class.java)
            val result = api.outcome { service.session() }
            assertEquals(Outcome.Err(ApiError.Offline), result)
        }

    @Test
    fun baseUrlAppendsAdminApiPrefix() {
        val api = client()
        assertEquals(
            "http://${server.hostName}:${server.port}/admin/api/session",
            api.apiUrl("session").toString(),
        )
        assertEquals(
            "https://biflok.example/admin/api/me",
            ApiClient.apiBaseUrl("https://biflok.example").resolve("me")!!.toString(),
        )
    }
}

private object NoopCookieJar : CookieJar {
    override fun saveFromResponse(
        url: HttpUrl,
        cookies: List<Cookie>,
    ) = Unit

    override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
}

@Serializable
private data class TestBody(
    val ok: Boolean = false,
)

private interface TestApi {
    @GET("session")
    suspend fun session(): TestBody
}
