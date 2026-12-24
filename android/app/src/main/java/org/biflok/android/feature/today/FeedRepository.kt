package org.biflok.android.feature.today

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.first
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.settings.AppSettings
import org.biflok.android.core.ui.parseServerInstant
import java.time.Instant

/** What the Today screen needs from the feed endpoint; read-only, never moves the worker cursor. */
interface FeedSource {
    suspend fun latest(): Outcome<List<FeedItem>>
}

data class FeedPollOutcome(
    val newItems: List<FeedItem>,
    val initial: Boolean,
    val cursor: String?,
)

/**
 * Reads the phone feed (03 §3.6). Handles strictly-after cursor paging, dedupes by item id
 * against persisted seen ids, and persists the cursor across restarts.
 */
class FeedRepository(
    private val clientFor: suspend () -> ApiClient,
    private val cursorStore: FeedCursorStore,
    private val now: () -> Instant = { Instant.now() },
) : FeedSource {
    override suspend fun latest(): Outcome<List<FeedItem>> {
        val client =
            try {
                clientFor()
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                return Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
            }
        val api = client.create(TodayApi::class.java)
        return when (val outcome = client.outcome { api.feed(after = null, limit = FEED_LIMIT) }) {
            is Outcome.Err -> outcome
            is Outcome.Ok ->
                Outcome.Ok(
                    outcome.value.items
                        .mapNotNull(FeedItem::from)
                        .distinctBy { it.id },
                )
        }
    }

    /**
     * Fetches items strictly after the stored cursor and advances it. The first call with no
     * stored cursor establishes a baseline and returns no new items for notification by default.
     */
    suspend fun pollNew(notifyOnInitial: Boolean = false): Outcome<FeedPollOutcome> {
        val savedCursor = cursorStore.readCursor()
        val client =
            try {
                clientFor()
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                return Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
            }
        val api = client.create(TodayApi::class.java)
        val response =
            when (val outcome = client.outcome { api.feed(after = savedCursor, limit = FEED_LIMIT) }) {
                is Outcome.Err -> return outcome
                is Outcome.Ok -> outcome.value
            }

        val initial = savedCursor == null
        val savedInstant = savedCursor?.let(::parseCursorInstant)
        val allItems = response.items.mapNotNull(FeedItem::from).distinctBy { it.id }
        val seenBefore = cursorStore.readSeenIds()

        val afterCursor =
            if (initial) {
                allItems
            } else {
                allItems.filter { item ->
                    val itemInstant = parseCursorInstant(item.at)
                    // Strictly-after: ignore anything at or below the saved cursor, and anything undated.
                    itemInstant != null && savedInstant != null && itemInstant.isAfter(savedInstant)
                }
            }
        val fresh = afterCursor.filter { it.id !in seenBefore }
        val resolvedCursor = nextCursor(savedCursor, response.cursor, allItems)
        val nextCursor =
            resolvedCursor ?: if (initial) {
                // Empty first response with no cursor: persist a baseline so the next item is new.
                now().toString()
            } else {
                null
            }

        if (allItems.isNotEmpty()) cursorStore.recordSeen(allItems.map { it.id })
        if (nextCursor != null && nextCursor != savedCursor) cursorStore.saveCursor(nextCursor)

        val newItems =
            when {
                initial && !notifyOnInitial -> emptyList()
                else -> fresh
            }
        return Outcome.Ok(FeedPollOutcome(newItems = newItems, initial = initial, cursor = nextCursor))
    }

    private fun nextCursor(
        saved: String?,
        responseCursor: String?,
        items: List<FeedItem>,
    ): String? {
        val candidates =
            buildList {
                if (!saved.isNullOrBlank()) add(saved)
                if (!responseCursor.isNullOrBlank()) add(responseCursor.trim())
                items.map { it.at }.filter { it.isNotBlank() }.forEach { add(it) }
            }
        if (candidates.isEmpty()) return saved
        val savedInstant = saved?.let(::parseCursorInstant)
        var best = saved
        var bestInstant = savedInstant
        candidates.forEach { candidate ->
            val instant = parseCursorInstant(candidate)
            when {
                best == null -> {
                    best = candidate
                    bestInstant = instant
                }
                instant != null && bestInstant != null && instant.isAfter(bestInstant) -> {
                    best = candidate
                    bestInstant = instant
                }
                instant != null && bestInstant == null -> {
                    best = candidate
                    bestInstant = instant
                }
            }
        }
        return best
    }

    companion object {
        const val FEED_LIMIT = 50

        fun parseCursorInstant(raw: String): Instant? = parseServerInstant(raw)

        fun create(
            settings: AppSettings,
            apiClientFor: (String) -> ApiClient,
            cursorStore: FeedCursorStore,
        ): FeedRepository =
            FeedRepository(
                clientFor = { apiClientFor(settings.serverUrl.first()) },
                cursorStore = cursorStore,
            )
    }
}
