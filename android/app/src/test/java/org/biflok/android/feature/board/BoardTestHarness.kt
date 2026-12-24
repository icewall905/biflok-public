package org.biflok.android.feature.board

import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.net.ApiClient
import java.util.concurrent.TimeUnit

fun boardFixture(name: String): String =
    checkNotNull(BoardTestHarness::class.java.classLoader?.getResource("fixtures/board/$name")) {
        "Missing board fixture: $name"
    }.readText()

class BoardTestHarness : AutoCloseable {
    val server = MockWebServer()

    init {
        server.start()
    }

    fun serverUrl(host: String = "localhost"): String = "http://$host:${server.port}"

    fun repository(isAdmin: Boolean = true): BoardRepository = BoardRepository(apiClient(), isAdmin = isAdmin)

    fun apiClient(): ApiClient =
        ApiClient(
            serverUrl = serverUrl(),
            cookieJar = NoopCookieJar,
            enableLogging = false,
            retryDelayMillis = 1,
        )

    fun enqueueJson(
        code: Int,
        fixture: String,
        vararg headers: Pair<String, String>,
    ) {
        enqueueBody(code, boardFixture(fixture), *headers)
    }

    fun enqueueBody(
        code: Int,
        body: String,
        vararg headers: Pair<String, String>,
    ) {
        val builder =
            MockResponse
                .Builder()
                .code(code)
                .addHeader("Content-Type", "application/json")
        headers.forEach { (name, value) -> builder.addHeader(name, value) }
        builder.body(body)
        server.enqueue(builder.build())
    }

    fun enqueueSse(body: String) {
        server.enqueue(
            MockResponse
                .Builder()
                .code(200)
                .addHeader("Content-Type", "text/event-stream")
                .body(body)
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
