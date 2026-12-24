package org.biflok.android.feature.widget

import kotlinx.serialization.Serializable
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

/**
 * The home screen widgets that show data. The entry names key the saved snapshots: do not rename.
 * [detailStats] marks a widget whose number tiles are as personal as its rows, so both hide together.
 */
enum class WidgetKind(
    val title: String,
    val link: String,
    val empty: String,
    val detailStats: Boolean = false,
) {
    Overview("Overview", "biflok://today", "Nothing needs you right now."),
    Mail("Mail", "biflok://mail", "Your inbox is empty."),
    ImportantMail("Important mail", "biflok://mail-triage", "No important mail."),
    Calendar("Calendar", "biflok://calendar", "Nothing in the next 7 days."),
    Reminders("Reminders", "biflok://reminders", "No reminders waiting."),
    Messages("Messages", "biflok://board/messages", "No messages yet."),
    Hive("Bees", "biflok://hive", "All bees are resting."),
    Research("Research and teams", "biflok://research", "No research or team runs yet."),
    Health("Health", "biflok://health", "No numbers for today yet.", detailStats = true),
    Desktop("Desktop", "biflok://desktop", "No PC is connected."),
}

enum class WidgetTone { Normal, Live, Attention }

@Serializable
data class WidgetStat(
    val value: String,
    val label: String,
    val link: String? = null,
)

@Serializable
data class WidgetRow(
    val title: String,
    val detail: String = "",
    val trailing: String = "",
    val link: String,
    val strong: Boolean = false,
    val tone: WidgetTone = WidgetTone.Normal,
    /** ISO date the row belongs to; rows of one day sit under one heading. */
    val day: String? = null,
    /** The row leaves the widget by itself after this moment, also when the phone is offline. */
    val expiresAt: Long? = null,
    /** Rows with the same key are one thing seen on several days; only the first one left is drawn. */
    val key: String? = null,
    /** ARGB colour of the calendar the row comes from. */
    val color: Long? = null,
)

/** What one widget last loaded. Kept on the phone so the widget draws without the network. */
@Serializable
data class WidgetSnapshot(
    val headline: String = "",
    val stats: List<WidgetStat> = emptyList(),
    val rows: List<WidgetRow> = emptyList(),
    val updatedAt: Long = 0,
    /** The person's timezone, when the rows are laid out by day. */
    val zone: String? = null,
    /** Why there is nothing to show, or why what is shown is old. */
    val problem: String? = null,
    val signedOut: Boolean = false,
) {
    fun zoneId(): ZoneId = zone?.let { runCatching { ZoneId.of(it) }.getOrNull() } ?: ZoneId.systemDefault()
}

/** One line of the drawn list: a day heading or a row. */
sealed interface WidgetLine {
    data class Heading(
        val text: String,
    ) : WidgetLine

    data class Item(
        val row: WidgetRow,
    ) : WidgetLine
}

/** What is drawn for a snapshot at a moment; over events are gone and the counts match the rows. */
data class WidgetView(
    val headline: String,
    val stats: List<WidgetStat>,
    val lines: List<WidgetLine>,
    val note: String?,
)

const val SIGNED_OUT_NOTE = "Open Biflok to sign in."
const val LOADING_NOTE = "Loading…"
const val HIDDEN_NOTE = "Details are hidden. Tap to open."

fun widgetView(
    kind: WidgetKind,
    snapshot: WidgetSnapshot?,
    showDetails: Boolean,
    now: Instant,
): WidgetView {
    if (snapshot == null) return WidgetView("", emptyList(), emptyList(), LOADING_NOTE)
    if (snapshot.signedOut) return WidgetView("", emptyList(), emptyList(), SIGNED_OUT_NOTE)
    val today = now.atZone(snapshot.zoneId()).toLocalDate()
    val seen = mutableSetOf<String>()
    val rows =
        snapshot.rows
            .filter { it.expiresAt == null || it.expiresAt > now.toEpochMilli() }
            .filter { it.key == null || seen.add(it.key) }
    val headline =
        if (snapshot.zone != null && rows.isNotEmpty()) {
            when (val count = rows.count { it.day == today.toString() }) {
                0 -> "Nothing more today"
                else -> "$count today"
            }
        } else {
            snapshot.headline
        }
    if (!showDetails) {
        val stats = if (kind.detailStats) emptyList() else snapshot.stats
        val note = snapshot.problem ?: if (rows.isNotEmpty() || kind.detailStats) HIDDEN_NOTE else kind.empty
        return WidgetView(headline, stats, emptyList(), note)
    }
    val lines =
        buildList {
            var day: String? = null
            rows.forEach { row ->
                if (row.day != null && row.day != day) {
                    day = row.day
                    add(WidgetLine.Heading(dayHeading(row.day, today)))
                }
                add(WidgetLine.Item(row))
            }
        }
    val nothing = lines.isEmpty() && (snapshot.stats.isEmpty() || kind == WidgetKind.Overview)
    return WidgetView(headline, snapshot.stats, lines, snapshot.problem ?: kind.empty.takeIf { nothing })
}

private fun dayHeading(
    day: String,
    today: LocalDate,
): String {
    val date = runCatching { LocalDate.parse(day) }.getOrNull() ?: return day
    return when (date) {
        today -> "Today"
        today.plusDays(1) -> "Tomorrow"
        else -> weekdayDate(date)
    }
}
