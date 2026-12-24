package org.biflok.android.feature.hive

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberUpdatedState
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.FlowPreview
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.debounce
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.OkHttpClient
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Sse

const val HIVE_EVENTS_PATH = "hive/events"
const val HIVE_RESET_EVENT = "reset"

val HIVE_EVENT_KINDS: Set<String> =
    setOf(
        "run.started",
        "run.step",
        "run.finished",
        "probe.checked",
        "board.posted",
        "team.round",
        "research.status",
        "bee.state",
        "hive.paused",
        HIVE_RESET_EVENT,
    )

/** Event kinds that affect the Hive, bee and run screens. */
val HIVE_REFRESH_KINDS: Set<String> =
    setOf(
        "run.started",
        "run.finished",
        "probe.checked",
        "bee.state",
        "hive.paused",
        "team.round",
        "research.status",
    )

@Serializable
private data class HiveEventEnvelope(
    val id: String? = null,
    val kind: String? = null,
    val at: String? = null,
    val data: JsonObject? = null,
)

data class HiveEvent(
    val kind: String,
    val id: String? = null,
    val at: String? = null,
    val data: JsonObject = JsonObject(emptyMap()),
) {
    val isReset: Boolean get() = kind == HIVE_RESET_EVENT
}

/** Parses one SSE frame from `/admin/api/hive/events`; unknown kinds and bad JSON are ignored. */
fun parseHiveEvent(
    kind: String?,
    raw: String,
): HiveEvent? {
    val normalizedKind = kind?.trim()?.takeIf { it.isNotEmpty() } ?: return null
    if (normalizedKind !in HIVE_EVENT_KINDS) return null
    if (normalizedKind == HIVE_RESET_EVENT) return HiveEvent(kind = normalizedKind)
    val element =
        runCatching { BiflokJson.parseToJsonElement(raw) as? JsonObject }.getOrNull()
            ?: return null
    val envelope =
        runCatching { BiflokJson.decodeFromJsonElement(HiveEventEnvelope.serializer(), element) }.getOrNull()
    val id =
        envelope?.id
            ?: (element["id"] as? JsonPrimitive)?.takeIf { it.isString }?.content
    val at =
        envelope?.at
            ?: (element["at"] as? JsonPrimitive)?.takeIf { it.isString }?.content
    val data = envelope?.data ?: element
    return HiveEvent(kind = normalizedKind, id = id, at = at, data = data)
}

/**
 * One shared foreground SSE client for `/admin/api/hive/events`.
 *
 * [start] opens the stream and [stop] closes it; callers drive this from the lifecycle.
 * Debounced refresh helpers coalesce bursts of events (default 1 s trailing edge) and also
 * pass through the server's `reset` event (meaning some events may have been missed).
 */
class EventsClient(
    private val apiClient: ApiClient,
    private val okHttpClient: OkHttpClient = apiClient.okHttpClient,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
    private val reconnectDelayMillis: Long = DEFAULT_RECONNECT_DELAY_MILLIS,
    private val debounceMillis: Long = DEFAULT_DEBOUNCE_MILLIS,
) {
    private val _events = MutableSharedFlow<HiveEvent>(extraBufferCapacity = 64)
    val events: SharedFlow<HiveEvent> = _events.asSharedFlow()

    /** Live subscribers of [events]; tests wait on it so no event is emitted before collection. */
    internal val subscriberCount: StateFlow<Int> get() = _events.subscriptionCount

    private val lock = Any()
    private var streamJob: Job? = null
    private val url = apiClient.apiUrl(HIVE_EVENTS_PATH)

    @Volatile
    private var lastEventId: String? = null

    fun start() {
        synchronized(lock) {
            if (streamJob?.isActive == true) return
            streamJob =
                scope.launch {
                    Sse
                        .flow(
                            client = okHttpClient,
                            url = url,
                            lastEventId = lastEventId,
                            reconnectDelayMillis = reconnectDelayMillis,
                        ).collect { frame ->
                            if (!frame.id.isNullOrEmpty()) lastEventId = frame.id
                            val event = parseHiveEvent(frame.event, frame.data) ?: return@collect
                            _events.tryEmit(event)
                        }
                }
        }
    }

    fun stop() {
        synchronized(lock) {
            streamJob?.cancel()
            streamJob = null
        }
    }

    fun isRunning(): Boolean = synchronized(lock) { streamJob?.isActive == true }

    fun lastSeenEventId(): String? = lastEventId

    /** Emits at most once per [debounceMillis] when matching events arrive, trailing edge. */
    @OptIn(FlowPreview::class, ExperimentalCoroutinesApi::class)
    fun debouncedRefresh(kinds: Set<String> = HIVE_REFRESH_KINDS): Flow<HiveEvent> =
        events
            .filter { it.kind == HIVE_RESET_EVENT || it.kind in kinds }
            .debounce(debounceMillis)

    fun close() {
        stop()
        scope.cancel()
    }

    companion object {
        const val DEFAULT_RECONNECT_DELAY_MILLIS = 1_000L
        const val DEFAULT_DEBOUNCE_MILLIS = 1_000L
    }
}

/**
 * Starts the shared event stream while the screen is STARTED and stops it when it leaves,
 * calling [onRefresh] on the debounced trailing edge of relevant events.
 */
@Composable
fun HiveEventsEffect(
    eventsClient: EventsClient,
    onRefresh: () -> Unit,
    enabled: Boolean = true,
    kinds: Set<String> = HIVE_REFRESH_KINDS,
) {
    val lifecycleOwner = LocalLifecycleOwner.current
    val currentOnRefresh by rememberUpdatedState(onRefresh)
    LaunchedEffect(eventsClient, lifecycleOwner, enabled, kinds) {
        if (!enabled) return@LaunchedEffect
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            eventsClient.start()
            try {
                eventsClient.debouncedRefresh(kinds).collect { currentOnRefresh() }
            } finally {
                eventsClient.stop()
            }
        }
    }
}
