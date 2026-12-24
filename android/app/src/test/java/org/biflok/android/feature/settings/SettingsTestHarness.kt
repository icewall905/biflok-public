package org.biflok.android.feature.settings

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.CookieCipher
import org.biflok.android.core.net.SecureCookieStore
import org.biflok.android.core.settings.AppSettings
import java.io.File
import java.nio.file.Files
import java.util.concurrent.TimeUnit

fun settingsFixture(name: String): String =
    checkNotNull(SettingsTestHarness::class.java.classLoader?.getResource("fixtures/settings/$name")) {
        "Missing settings fixture: $name"
    }.readText()

class SettingsTestHarness : AutoCloseable {
    val server = MockWebServer()
    private val directory: File = Files.createTempDirectory("biflok-settings-feature-test").toFile()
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

    fun serverUrl(host: String = "localhost"): String = "http://$host:${server.port}"

    fun apiClient(serverUrl: String = serverUrl()): ApiClient =
        ApiClient(
            serverUrl = serverUrl,
            cookieJar = cookieJar,
            enableLogging = false,
            retryDelayMillis = 1,
        )

    fun repository(): SettingsRepository = SettingsRepository { apiClient() }

    fun enqueueFixture(
        name: String,
        code: Int = 200,
    ) {
        enqueueRaw(settingsFixture(name), code)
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

    fun takeRequest(): RecordedRequest = server.takeRequest(2, TimeUnit.SECONDS) ?: error("No request reached MockWebServer")

    override fun close() {
        server.close()
        scope.cancel()
        directory.deleteRecursively()
    }
}
