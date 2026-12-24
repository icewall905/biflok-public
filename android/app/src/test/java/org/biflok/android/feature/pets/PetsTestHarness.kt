package org.biflok.android.feature.pets

import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.net.ApiClient
import java.util.concurrent.TimeUnit

fun petFixture(name: String): String =
    checkNotNull(PetsTestHarness::class.java.classLoader?.getResource("fixtures/pets/$name")) {
        "Missing pets fixture: $name"
    }.readText()

class PetsTestHarness : AutoCloseable {
    val server = MockWebServer()

    init {
        server.start()
    }

    fun serverUrl(host: String = "localhost"): String = "http://$host:${server.port}"

    fun apiClient(serverUrl: String = serverUrl()): ApiClient =
        ApiClient(
            serverUrl = serverUrl,
            cookieJar = NoopCookieJar,
            enableLogging = false,
            retryDelayMillis = 1,
        )

    fun repository(): PetsRepository = PetsRepository(apiClient())

    fun enqueueJson(
        code: Int,
        fixture: String,
    ) {
        server.enqueue(
            MockResponse
                .Builder()
                .code(code)
                .addHeader("Content-Type", "application/json")
                .body(petFixture(fixture))
                .build(),
        )
    }

    fun takeRequest(): mockwebserver3.RecordedRequest = server.takeRequest(2, TimeUnit.SECONDS)!!

    override fun close() {
        server.close()
    }

    private object NoopCookieJar : CookieJar {
        override fun saveFromResponse(
            url: HttpUrl,
            cookies: List<Cookie>,
        ) = Unit

        override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
    }
}
