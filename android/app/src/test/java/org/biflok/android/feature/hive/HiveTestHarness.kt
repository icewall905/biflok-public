package org.biflok.android.feature.hive

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestDispatcher
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.net.ApiClient
import org.junit.rules.TestWatcher
import org.junit.runner.Description

fun hiveFixture(name: String): String =
    checkNotNull(HiveTestHarness::class.java.classLoader?.getResource("fixtures/hive/$name")) {
        "Missing hive fixture: $name"
    }.readText()

private object EmptyCookieJar : CookieJar {
    override fun saveFromResponse(
        url: HttpUrl,
        cookies: List<Cookie>,
    ) = Unit

    override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
}

class HiveTestHarness : AutoCloseable {
    val server = MockWebServer()
    val apiClient: ApiClient
        get() =
            ApiClient(
                serverUrl = serverUrl(),
                cookieJar = EmptyCookieJar,
                enableLogging = false,
                retryDelayMillis = 1,
            )
    val repository: HiveRepository
        get() = HiveRepository(apiClient)

    init {
        server.start()
    }

    fun serverUrl(): String = "http://localhost:${server.port}"

    fun enqueueFixture(
        fixture: String,
        code: Int = 200,
    ) {
        enqueueJson(code, hiveFixture(fixture))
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

    fun enqueueSse(fixture: String) {
        server.enqueue(
            MockResponse
                .Builder()
                .code(200)
                .addHeader("Content-Type", "text/event-stream")
                .body(hiveFixture(fixture))
                .build(),
        )
    }

    fun enqueueSseBody(body: String) {
        server.enqueue(
            MockResponse
                .Builder()
                .code(200)
                .addHeader("Content-Type", "text/event-stream")
                .body(body)
                .build(),
        )
    }

    override fun close() {
        server.close()
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
class HiveMainDispatcherRule(
    val dispatcher: TestDispatcher = UnconfinedTestDispatcher(),
) : TestWatcher() {
    override fun starting(description: Description) {
        Dispatchers.setMain(dispatcher)
    }

    override fun finished(description: Description) {
        Dispatchers.resetMain()
    }
}
