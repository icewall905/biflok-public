package org.biflok.android.feature.teams

import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.net.ApiClient
import java.util.concurrent.TimeUnit

fun teamsFixture(name: String): String =
    checkNotNull(TeamsTestHarness::class.java.classLoader?.getResource("fixtures/teams/$name")) {
        "Missing teams fixture: $name"
    }.readText()

class TeamsTestHarness : AutoCloseable {
    val server = MockWebServer()
    val cookieJar: CookieJar = NoopCookieJar

    init {
        server.start()
    }

    fun serverUrl(): String = "http://localhost:${server.port}"

    fun apiClient(): ApiClient =
        ApiClient(
            serverUrl = serverUrl(),
            cookieJar = cookieJar,
            enableLogging = false,
            retryDelayMillis = 1,
        )

    fun repository(): TeamsRepository = TeamsRepository(apiClient())

    fun enqueueFixture(
        code: Int,
        fixture: String,
    ) {
        enqueueJson(code, teamsFixture(fixture))
    }

    fun enqueueJson(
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

    fun takeRequest(): RecordedRequest = server.takeRequest(2, TimeUnit.SECONDS)!!

    fun takeRequestOrNull(): RecordedRequest? = server.takeRequest(200, TimeUnit.MILLISECONDS)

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
