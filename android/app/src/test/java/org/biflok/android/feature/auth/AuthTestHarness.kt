package org.biflok.android.feature.auth

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.Cookie
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.CookieCipher
import org.biflok.android.core.net.SecureCookieStore
import org.biflok.android.core.net.SessionCookieJar
import org.biflok.android.core.net.SessionEvents
import org.biflok.android.core.settings.AppSettings
import java.io.File
import java.nio.file.Files
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.atomic.AtomicInteger

fun authFixture(name: String): String =
    checkNotNull(AuthTestHarness::class.java.classLoader?.getResource("fixtures/auth/$name")) {
        "Missing auth fixture: $name"
    }.readText()

class AuthTestHarness : AutoCloseable {
    val server = MockWebServer()
    private val directory: File = Files.createTempDirectory("biflok-auth-test").toFile()
    private val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
    val dataStore: DataStore<Preferences> =
        PreferenceDataStoreFactory.create(
            scope = scope,
            produceFile = { File(directory, "settings.preferences_pb") },
        )
    private val cipher =
        object : CookieCipher {
            override fun encrypt(plaintext: ByteArray): ByteArray = plaintext.reversedArray()

            override fun decrypt(ciphertext: ByteArray): ByteArray = ciphertext.reversedArray()
        }
    val cookieStore = SecureCookieStore(dataStore, cipher)
    val cookieJar = SessionCookieJar(cookieStore)
    val sessionEvents = SessionEvents()
    val settings = AppSettings(dataStore, cookieStore)
    val clearedCount = AtomicInteger(0)

    val repository =
        SessionRepository(
            settings = settings,
            cookieJar = cookieJar,
            apiClientFor = ::apiClient,
            sessionExpired = sessionEvents.expired,
            onSessionCleared = { clearedCount.incrementAndGet() },
        )

    /**
     * Screen tests start several requests at once (Today alone loads five), so a single FIFO queue
     * hands responses to whichever request arrives first. [routeByPath] answers `login`, `session`
     * and `logout` from their own queues and every other path with 404, whatever the order.
     */
    private var routed = false
    private val routes = ConcurrentHashMap<String, ConcurrentLinkedQueue<MockResponse>>()

    /** Request and response lines the app's own client logged, for failure messages. */
    val httpLog: MutableList<String> = java.util.Collections.synchronizedList(mutableListOf())

    /** Every path the server saw, in arrival order, for failure messages. */
    val paths: MutableList<String> = java.util.Collections.synchronizedList(mutableListOf())

    init {
        server.start()
    }

    fun routeByPath() {
        routed = true
        server.dispatcher =
            object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.url.encodedPath
                    paths += path
                    val endpoint = path.substringAfterLast('/')
                    return routes[endpoint]?.poll() ?: notFound()
                }
            }
    }

    private fun notFound(): MockResponse =
        MockResponse
            .Builder()
            .code(404)
            .addHeader("Content-Type", "application/json")
            .body("""{"detail":"not found"}""")
            .build()

    /** Queues [response] for the auth endpoint [endpoint] (`login`, `session`, `logout`) when routed. */
    fun enqueueFor(
        endpoint: String,
        response: MockResponse,
    ) {
        if (routed) {
            routes.getOrPut(endpoint) { ConcurrentLinkedQueue() }.add(response)
        } else {
            server.enqueue(response)
        }
    }

    fun apiClient(serverUrl: String): ApiClient =
        ApiClient(
            serverUrl = serverUrl,
            cookieJar = cookieJar,
            sessionEvents = sessionEvents,
            enableLogging = true,
            loggingLogger = { line -> if (line.startsWith("-->") || line.startsWith("<--")) httpLog += line },
            retryDelayMillis = 1,
        )

    fun serverUrl(host: String = "localhost"): String = "http://$host:${server.port}"

    /** Persists a `biflok_session` cookie as if a previous process signed in. */
    fun seedCookie(token: String = "admin-token") {
        val api = apiClient(serverUrl())
        val cookie =
            Cookie
                .Builder()
                .name(SessionCookieJar.SESSION_COOKIE_NAME)
                .value(token)
                .domain(api.apiBaseUrl.host)
                .path("/admin/api")
                .expiresAt(System.currentTimeMillis() + 3_600_000L)
                .httpOnly()
                .build()
        cookieJar.saveFromResponse(api.apiBaseUrl, listOf(cookie))
    }

    fun enqueueJson(
        code: Int,
        fixture: String,
        vararg headers: Pair<String, String>,
    ) {
        val builder =
            MockResponse
                .Builder()
                .code(code)
                .addHeader("Content-Type", "application/json")
        headers.forEach { (name, value) -> builder.addHeader(name, value) }
        builder.body(authFixture(fixture))
        enqueueFor(fixture.substringBefore('_').substringBefore('.'), builder.build())
    }

    fun sessionCookie(token: String): Pair<String, String> =
        "Set-Cookie" to "biflok_session=$token; Path=/admin/api; Max-Age=2592000; HttpOnly; SameSite=Strict"

    fun prefValuesContain(text: String): Boolean =
        runBlocking {
            dataStore
                .data
                .first()
                .asMap()
                .values
                .any { value -> value.toString().contains(text) }
        }

    override fun close() {
        server.close()
        scope.cancel()
        directory.deleteRecursively()
    }
}
