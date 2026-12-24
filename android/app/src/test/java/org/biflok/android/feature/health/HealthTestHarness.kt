package org.biflok.android.feature.health

import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.net.ApiClient
import java.util.concurrent.TimeUnit

/** Local MockWebServer, fixture reader and wait helpers for the health feature tests. */
class HealthTestHarness : AutoCloseable {
    val server = MockWebServer()

    init {
        server.start()
    }

    fun repository(): HealthRepository =
        HealthRepository(
            ApiClient(
                serverUrl = "http://localhost:${server.port}",
                cookieJar = NoopHealthCookieJar,
                enableLogging = false,
                retryDelayMillis = 1,
            ),
        )

    fun fixture(name: String): String =
        checkNotNull(javaClass.classLoader?.getResource("fixtures/health/$name")) {
            "Missing health fixture: $name"
        }.readText()

    fun enqueue(
        name: String,
        contentType: String = "application/json",
        code: Int = 200,
        body: String = fixture(name),
    ) {
        server.enqueue(
            MockResponse
                .Builder()
                .code(code)
                .addHeader("Content-Type", contentType)
                .body(body)
                .build(),
        )
    }

    fun takeRequest(): RecordedRequest =
        checkNotNull(server.takeRequest(2, TimeUnit.SECONDS)) {
            "No request reached MockWebServer"
        }

    fun awaitUntil(condition: () -> Boolean) {
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5)
        while (!condition()) {
            check(System.nanoTime() < deadline) { "Condition not met within 5s" }
            Thread.sleep(10)
        }
    }

    override fun close() {
        server.close()
    }

    private object NoopHealthCookieJar : CookieJar {
        override fun saveFromResponse(
            url: HttpUrl,
            cookies: List<Cookie>,
        ) = Unit

        override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
    }
}
