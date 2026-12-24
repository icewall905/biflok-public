package org.biflok.android.feature.mailtriage

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.net.ApiClient
import org.junit.rules.TestWatcher
import org.junit.runner.Description
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

fun mailTriageFixture(name: String): String =
    checkNotNull(MailTriageTestHarness::class.java.classLoader?.getResource("fixtures/mailtriage/$name")) {
        "Missing mailtriage fixture: $name"
    }.readText()

class MailTriageTestHarness : AutoCloseable {
    val server = MockWebServer()

    init {
        server.start()
    }

    fun serverUrl(): String = "http://localhost:${server.port}"

    fun repository(): MailTriageRepository =
        MailTriageRepository(
            ApiClient(
                serverUrl = serverUrl(),
                cookieJar = NoopMailTriageCookieJar,
                enableLogging = false,
                retryDelayMillis = 1,
            ),
        )

    fun enqueueFixture(
        fixture: String,
        code: Int = 200,
    ) {
        server.enqueue(
            MockResponse
                .Builder()
                .code(code)
                .addHeader("Content-Type", "application/json")
                .body(mailTriageFixture(fixture))
                .build(),
        )
    }

    fun enqueueJson(
        code: Int,
        body: String,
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

    /** Holds the answer for [delayMillis], so a test can change the query while it is in flight. */
    fun enqueueDelayedJson(
        code: Int,
        body: String,
        delayMillis: Long,
    ) {
        server.enqueue(
            MockResponse
                .Builder()
                .code(code)
                .addHeader("Content-Type", "application/json")
                .body(body)
                .headersDelay(delayMillis, java.util.concurrent.TimeUnit.MILLISECONDS)
                .build(),
        )
    }

    fun takeRequest(): RecordedRequest = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS)) { "No request reached MockWebServer" }

    override fun close() {
        server.close()
    }

    private object NoopMailTriageCookieJar : CookieJar {
        override fun saveFromResponse(
            url: HttpUrl,
            cookies: List<Cookie>,
        ) = Unit

        override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
    }
}

/**
 * ViewModels post their state from Main's scope. Biflok's Retrofit client runs the calls on
 * OkHttp's own threads, so Main is a real thread pool here (test threads only); the tests wait
 * for the state below rather than for virtual time.
 */
class MailTriageMainDispatcherRule : TestWatcher() {
    private val dispatcher = Executors.newSingleThreadExecutor().asCoroutineDispatcher()

    override fun starting(description: Description) {
        Dispatchers.setMain(dispatcher)
    }

    override fun finished(description: Description) {
        Dispatchers.resetMain()
        dispatcher.close()
    }
}
