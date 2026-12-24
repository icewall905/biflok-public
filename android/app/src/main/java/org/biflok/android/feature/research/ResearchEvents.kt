package org.biflok.android.feature.research

import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.intOrNull
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Sse
import org.biflok.android.core.net.SseEvent

sealed interface ResearchEvent {
    data class Status(
        val reportId: Int?,
    ) : ResearchEvent

    data object Reset : ResearchEvent
}

interface ResearchEventSource {
    fun debouncedRefresh(reportId: Int? = null): Flow<ResearchEvent>
}

/** Parses one server SSE frame into a research event. */
fun parseResearchEvent(
    kind: String?,
    rawData: String?,
): ResearchEvent? =
    when (kind) {
        "reset" -> ResearchEvent.Reset
        "research.status" -> {
            val root = parseJsonObject(rawData) ?: return null
            val nested = root["data"] as? JsonObject
            val payload = nested ?: root
            val reportId =
                (payload["report_id"] as? JsonPrimitive)?.intOrNull
                    ?: (root["report_id"] as? JsonPrimitive)?.intOrNull
            ResearchEvent.Status(reportId = reportId)
        }
        else -> null
    }

private fun parseJsonObject(raw: String?): JsonObject? {
    if (raw.isNullOrBlank()) return null
    return runCatching { BiflokJson.parseToJsonElement(raw) }.getOrNull() as? JsonObject
}

/** Trailing debounce: emits the latest value after [waitMillis] of silence. */
fun <T> Flow<T>.debounceResearchTrailing(waitMillis: Long): Flow<T> =
    channelFlow {
        if (waitMillis <= 0L) {
            collect { send(it) }
            return@channelFlow
        }
        var pending: T? = null
        var timer: Job? = null
        collect { value ->
            pending = value
            timer?.cancel()
            timer =
                launch {
                    delay(waitMillis)
                    val latest = pending
                    pending = null
                    if (latest != null) send(latest)
                }
        }
        timer?.join()
    }

/**
 * Live research status updates over `/admin/api/hive/events` (`research.status` and `reset`).
 * Bursts of events are collapsed with a trailing debounce (default 1 s).
 */
class ResearchEvents(
    private val apiClient: ApiClient,
    private val reconnectDelayMillis: Long = DEFAULT_RECONNECT_DELAY_MILLIS,
    private val debounceMillis: Long = DEFAULT_DEBOUNCE_MILLIS,
) : ResearchEventSource {
    private val lock = Any()

    @Volatile
    private var lastEventId: String? = null

    @Volatile
    private var started = false

    fun lastSeenEventId(): String? = lastEventId

    /**
     * Opens the shared Hive SSE stream. The last seen event id is kept on this instance and
     * resent as `Last-Event-ID` after a stop/start. Every collection after the first emits
     * [ResearchEvent.Reset] so reports changed while backgrounded are refreshed.
     */
    fun events(): Flow<ResearchEvent> =
        channelFlow {
            val restarted = synchronized(lock) { started.also { started = true } }
            if (restarted) send(ResearchEvent.Reset)
            Sse
                .flow(
                    client = apiClient.okHttpClient,
                    url = apiClient.apiUrl("hive/events"),
                    lastEventId = lastEventId,
                    reconnectDelayMillis = reconnectDelayMillis,
                ).collect { frame: SseEvent ->
                    if (!frame.id.isNullOrEmpty()) {
                        synchronized(lock) { lastEventId = frame.id }
                    }
                    parseResearchEvent(frame.event, frame.data)?.let { send(it) }
                }
        }

    fun refreshEvents(reportId: Int? = null): Flow<ResearchEvent> =
        events().filter { event ->
            when (event) {
                ResearchEvent.Reset -> true
                is ResearchEvent.Status -> reportId == null || event.reportId == null || event.reportId == reportId
            }
        }

    override fun debouncedRefresh(reportId: Int?): Flow<ResearchEvent> = refreshEvents(reportId).debounceResearchTrailing(debounceMillis)

    companion object {
        const val DEFAULT_DEBOUNCE_MILLIS = 1_000L
        const val DEFAULT_RECONNECT_DELAY_MILLIS = 1_000L
    }
}
