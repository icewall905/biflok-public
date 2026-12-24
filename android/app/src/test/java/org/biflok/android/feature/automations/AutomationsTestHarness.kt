package org.biflok.android.feature.automations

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
import java.util.concurrent.TimeUnit

fun automationFixture(name: String): String =
    checkNotNull(AutomationsTestHarness::class.java.classLoader?.getResource("fixtures/automations/$name")) {
        "Missing automations fixture: $name"
    }.readText()

class AutomationsTestHarness : AutoCloseable {
    val server = MockWebServer()

    init {
        server.start()
    }

    fun serverUrl(): String = "http://localhost:${server.port}"

    fun apiClient(): ApiClient =
        ApiClient(
            serverUrl = serverUrl(),
            cookieJar = NoopAutomationsCookieJar,
            enableLogging = false,
            retryDelayMillis = 1,
        )

    fun repository(): AutomationsRepository = AutomationsRepository(apiClient())

    fun enqueueFixture(
        fixture: String,
        code: Int = 200,
    ) {
        server.enqueue(
            MockResponse
                .Builder()
                .code(code)
                .addHeader("Content-Type", "application/json")
                .body(automationFixture(fixture))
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

    fun takeRequest(): mockwebserver3.RecordedRequest =
        checkNotNull(server.takeRequest(2, TimeUnit.SECONDS)) { "No request reached MockWebServer" }

    override fun close() {
        server.close()
    }

    private object NoopAutomationsCookieJar : CookieJar {
        override fun saveFromResponse(
            url: HttpUrl,
            cookies: List<Cookie>,
        ) = Unit

        override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
class AutomationsMainDispatcherRule(
    val dispatcher: TestDispatcher = UnconfinedTestDispatcher(),
) : TestWatcher() {
    override fun starting(description: Description) {
        Dispatchers.setMain(dispatcher)
    }

    override fun finished(description: Description) {
        Dispatchers.resetMain()
    }
}
