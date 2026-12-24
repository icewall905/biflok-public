package org.biflok.android.feature.board

import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.CoroutineScope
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

sealed interface BoardEvent {
    data class Posted(
        val threadId: Int?,
        val postId: Int?,
    ) : BoardEvent

    data object Reset : BoardEvent
}

interface BoardEventSource {
    fun debouncedRefresh(threadId: Int? = null): Flow<BoardEvent>
}

/** Parses one server SSE frame (`event:` kind plus JSON data) into a board event. */
fun parseBoardEvent(
    kind: String?,
    rawData: String?,
): BoardEvent? =
    when (kind) {
        "reset" -> BoardEvent.Reset
        "board.posted" -> {
            val root = parseJsonObject(rawData) ?: return null
            val nested = root["data"] as? JsonObject
            val payload = nested ?: root
            val threadId =
                (payload["thread_id"] as? JsonPrimitive)?.intOrNull
                    ?: (root["thread_id"] as? JsonPrimitive)?.intOrNull
            val postId =
                (payload["post_id"] as? JsonPrimitive)?.intOrNull
                    ?: (root["post_id"] as? JsonPrimitive)?.intOrNull
            BoardEvent.Posted(threadId = threadId, postId = postId)
        }
        else -> null
    }

private fun parseJsonObject(raw: String?): JsonObject? {
    if (raw.isNullOrBlank()) return null
    return runCatching { BiflokJson.parseToJsonElement(raw) }.getOrNull() as? JsonObject
}

/** Trailing debounce: emits the latest value after [waitMillis] of silence. */
fun <T> Flow<T>.debounceTrailing(waitMillis: Long): Flow<T> =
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
 * Live board updates over the shared `/admin/api/hive/events` SSE stream.
 * `board.posted` (and `reset`) trigger a trailing 1 s debounced refresh.
 */
class BoardEvents(
    private val apiClient: ApiClient,
    private val reconnectDelayMillis: Long = DEFAULT_RECONNECT_DELAY_MILLIS,
    private val debounceMillis: Long = DEFAULT_DEBOUNCE_MILLIS,
) : BoardEventSource {
    private val lock = Any()

    @Volatile
    private var lastEventId: String? = null

    @Volatile
    private var started = false

    fun lastSeenEventId(): String? = lastEventId

    /**
     * Opens the shared board SSE stream for one collection lifetime. The last seen event id is
     * kept on this instance and resent as `Last-Event-ID` after a stop/start. Every collection
     * after the first emits [BoardEvent.Reset] so posts made while backgrounded are refreshed.
     */
    fun events(): Flow<BoardEvent> =
        channelFlow {
            val restarted = synchronized(lock) { started.also { started = true } }
            if (restarted) send(BoardEvent.Reset)
            Sse
                .flow(
                    client = apiClient.okHttpClient,
                    url = apiClient.apiUrl("hive/events"),
                    lastEventId = lastEventId,
                    reconnectDelayMillis = reconnectDelayMillis,
                ).collect { frame ->
                    if (!frame.id.isNullOrEmpty()) {
                        synchronized(lock) { lastEventId = frame.id }
                    }
                    parseBoardEvent(frame.event, frame.data)?.let { send(it) }
                }
        }

    fun refreshEvents(threadId: Int? = null): Flow<BoardEvent> =
        events().filter { event ->
            when (event) {
                BoardEvent.Reset -> true
                is BoardEvent.Posted -> threadId == null || event.threadId == threadId
            }
        }

    override fun debouncedRefresh(threadId: Int?): Flow<BoardEvent> = refreshEvents(threadId).debounceTrailing(debounceMillis)

    /** Collects debounced refreshes only while the lifecycle is at least STARTED. */
    fun collectForLifecycle(
        scope: CoroutineScope,
        lifecycleOwner: LifecycleOwner,
        threadId: Int? = null,
        onRefresh: suspend (BoardEvent) -> Unit,
    ): Job =
        scope.launch {
            lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                debouncedRefresh(threadId).collect { event -> onRefresh(event) }
            }
        }

    fun collectForLifecycle(
        lifecycleOwner: LifecycleOwner,
        threadId: Int? = null,
        onRefresh: suspend (BoardEvent) -> Unit,
    ): Job =
        collectForLifecycle(
            scope = lifecycleOwner.lifecycleScope,
            lifecycleOwner = lifecycleOwner,
            threadId = threadId,
            onRefresh = onRefresh,
        )

    companion object {
        const val DEFAULT_DEBOUNCE_MILLIS = 1_000L
        const val DEFAULT_RECONNECT_DELAY_MILLIS = 1_000L
    }
}
