package org.biflok.android.feature.me

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestDispatcher
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import kotlinx.serialization.KSerializer
import kotlinx.serialization.builtins.ListSerializer
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.junit.rules.TestWatcher
import org.junit.runner.Description
import java.util.concurrent.TimeUnit

fun meFixture(name: String): String =
    checkNotNull(MeTestHarness::class.java.classLoader?.getResource("fixtures/me/$name")) {
        "Missing me fixture: $name"
    }.readText()

object MeFixtures {
    fun jobsUpcoming(): List<MeJobDto> = decodeList("jobs_upcoming.json", MeJobDto.serializer())

    fun jobsHistory(): List<MeJobDto> = decodeList("jobs_history.json", MeJobDto.serializer())

    fun schedules(): List<MeScheduleDto> = decodeList("schedules.json", MeScheduleDto.serializer())

    fun memoriesActive(): List<MemoryDto> = decodeList("memories_active.json", MemoryDto.serializer())

    fun memoriesPending(): List<MemoryDto> = decodeList("memories_pending.json", MemoryDto.serializer())

    fun memoryForgetResponse(): MemoryChangeResponseDto = decode("memory_forget.json", MemoryChangeResponseDto.serializer())

    fun jobAcknowledge(): JobAcknowledgeDto = decode("job_acknowledge.json", JobAcknowledgeDto.serializer())

    fun jobSnooze(): JobSnoozeDto = decode("job_snooze.json", JobSnoozeDto.serializer())

    private fun <T> decode(
        name: String,
        serializer: KSerializer<T>,
    ): T = BiflokJson.decodeFromString(serializer, meFixture(name))

    private fun <T> decodeList(
        name: String,
        serializer: KSerializer<T>,
    ): List<T> = BiflokJson.decodeFromString(ListSerializer(serializer), meFixture(name))
}

class MeTestHarness : AutoCloseable {
    val server = MockWebServer()

    init {
        server.start()
    }

    fun serverUrl(): String = "http://localhost:${server.port}"

    fun apiClient(serverUrl: String = serverUrl()): ApiClient =
        ApiClient(
            serverUrl = serverUrl,
            cookieJar = NoopMeCookieJar,
            enableLogging = false,
            retryDelayMillis = 1,
        )

    fun repository(): MeRepository = MeRepository(apiClient())

    fun enqueueFixture(
        fixture: String,
        code: Int = 200,
    ) {
        enqueueRaw(code, meFixture(fixture))
    }

    fun enqueueRaw(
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

    private object NoopMeCookieJar : CookieJar {
        override fun saveFromResponse(
            url: HttpUrl,
            cookies: List<Cookie>,
        ) = Unit

        override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
class MeMainDispatcherRule(
    val dispatcher: TestDispatcher = UnconfinedTestDispatcher(),
) : TestWatcher() {
    override fun starting(description: Description) {
        Dispatchers.setMain(dispatcher)
    }

    override fun finished(description: Description) {
        Dispatchers.resetMain()
    }
}
