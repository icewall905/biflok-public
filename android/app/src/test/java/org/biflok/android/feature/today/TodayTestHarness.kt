package org.biflok.android.feature.today

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.CookieCipher
import org.biflok.android.core.net.SecureCookieStore
import org.biflok.android.core.settings.AppSettings
import java.io.File
import java.nio.file.Files
import java.time.Instant

fun todayFixture(name: String): String =
    checkNotNull(TodayTestHarness::class.java.classLoader?.getResource("fixtures/today/$name")) {
        "Missing today fixture: $name"
    }.readText()

class TodayTestHarness : AutoCloseable {
    val server = MockWebServer()
    private val directory: File = Files.createTempDirectory("biflok-today-test").toFile()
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
    val settings = AppSettings(dataStore, cookieStore)
    val cursorStore = FeedCursorStore(dataStore)

    private val cookieJar =
        object : CookieJar {
            override fun saveFromResponse(
                url: HttpUrl,
                cookies: List<Cookie>,
            ) = Unit

            override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
        }

    init {
        server.start()
    }

    fun serverUrl(): String = "http://localhost:${server.port}"

    private val client: ApiClient by lazy {
        ApiClient(
            serverUrl = serverUrl(),
            cookieJar = cookieJar,
            enableLogging = false,
            retryDelayMillis = 1,
        )
    }

    fun apiClient(): ApiClient = client

    fun repository(now: () -> Instant = { FIXED_NOW }): FeedRepository =
        FeedRepository(clientFor = { apiClient() }, cursorStore = cursorStore, now = now)

    fun todayRepository(
        feedRepository: FeedRepository = repository(),
        now: () -> Instant = { FIXED_NOW },
    ): TodayRepository = TodayRepository(clientFor = { apiClient() }, feedSource = feedRepository, now = now)

    fun enqueueJson(
        fixture: String,
        code: Int = 200,
    ) {
        enqueueRaw(todayFixture(fixture), code)
    }

    fun enqueueRaw(
        body: String,
        code: Int = 200,
    ) {
        server.enqueue(
            MockResponse
                .Builder()
                .code(code)
                .addHeader("Content-Type", "application/json")
                .body(body)
                .build(),
        )
    }

    fun enqueueError(
        code: Int,
        detail: String,
    ) {
        enqueueRaw("""{"detail":${kotlinx.serialization.json.JsonPrimitive(detail)}}""", code)
    }

    override fun close() {
        server.close()
        scope.cancel()
        directory.deleteRecursively()
    }

    companion object {
        /** Fixed wall clock so fixture-driven tests can never depend on the real date. */
        val FIXED_NOW: Instant = Instant.parse("2026-12-16T17:00:00Z")
    }
}
