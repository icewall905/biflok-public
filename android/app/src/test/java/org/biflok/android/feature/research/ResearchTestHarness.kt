package org.biflok.android.feature.research

import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import java.util.concurrent.TimeUnit

fun researchFixture(name: String): String =
    checkNotNull(ResearchTestHarness::class.java.classLoader?.getResource("fixtures/research/$name")) {
        "Missing research fixture: $name"
    }.readText()

object ResearchFixtures {
    fun list(): ResearchListResponseDto = decode("list.json", ResearchListResponseDto.serializer())

    fun listBefore(): ResearchListResponseDto = decode("list_before.json", ResearchListResponseDto.serializer())

    fun report(): ResearchReportResponseDto = decode("report.json", ResearchReportResponseDto.serializer())

    fun failedReport(): ResearchReportResponseDto = decode("report_failed.json", ResearchReportResponseDto.serializer())

    fun runningReport(): ResearchReportResponseDto = decode("report_running.json", ResearchReportResponseDto.serializer())

    fun start(): ResearchStartResponseDto = decode("start.json", ResearchStartResponseDto.serializer())

    fun cancel(): ResearchCancelResponseDto = decode("cancel.json", ResearchCancelResponseDto.serializer())

    fun delete(): ResearchDeleteResponseDto = decode("delete.json", ResearchDeleteResponseDto.serializer())

    private fun <T> decode(
        name: String,
        serializer: kotlinx.serialization.KSerializer<T>,
    ): T = BiflokJson.decodeFromString(serializer, researchFixture(name))
}

class ResearchTestHarness : AutoCloseable {
    val server = MockWebServer()

    init {
        server.start()
    }

    fun serverUrl(): String = "http://localhost:${server.port}"

    fun apiClient(): ApiClient = apiClientForUrl(serverUrl())

    fun apiClientForUrl(url: String): ApiClient =
        ApiClient(
            serverUrl = url,
            cookieJar = NoopCookieJar,
            enableLogging = false,
            retryDelayMillis = 1,
        )

    fun repository(isAdmin: Boolean = true): ResearchRepository = ResearchRepository(apiClient(), isAdmin)

    fun enqueueFixture(
        name: String,
        code: Int = 200,
    ) {
        enqueueBody(code, researchFixture(name))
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
