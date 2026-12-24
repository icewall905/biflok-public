package org.biflok.android.feature.hive

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import org.biflok.android.core.ui.parseServerInstant
import org.biflok.android.core.ui.relativeTime
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

// The Hive stage's model, the same rules as the console's web/src/lib/hive-stage.ts: every bee is
// in the one place that says what it is up to.

enum class HivePlace(
    val title: String,
) {
    Out("Out working"),
    Door("Needs you"),
    Back("Just back"),
    Comb("Resting"),
}

/** A run shorter than this still shows its bee out working, or nobody would ever see it leave. */
const val MIN_OUT_MILLIS = 6_000L

/** After this long, what a bee brought home is old news and it goes back to its cell. */
const val BACK_FOR_MILLIS = 60 * 60_000L

/** A run whose end was never heard stops counting after this; the server's list is the truth. */
private const val LOST_MILLIS = 20_000L

/** A run heard on the event stream: when the bee left and, once it finished, that it is home. */
data class Flight(
    val run: String?,
    val left: Long,
    val home: Boolean = false,
) {
    fun aloft(now: Long): Boolean = now < left + if (home) MIN_OUT_MILLIS else LOST_MILLIS
}

private fun JsonObject.text(key: String): String? = runCatching { this[key]?.jsonPrimitive?.contentOrNull }.getOrNull()

fun applyRunEvent(
    flights: Map<String, Flight>,
    event: HiveEvent,
    now: Long,
): Map<String, Flight> {
    if (event.isReset) return emptyMap()
    val bee = event.data.text("bee_id")?.takeIf { it.isNotEmpty() } ?: return flights
    val run = event.data.text("run_id")
    if (event.kind == "run.started") return flights + (bee to Flight(run, now))
    val flight = flights[bee]
    if (event.kind != "run.finished" || flight == null || flight.run != run) return flights
    // A skipped run did no work, so the bee never left.
    if (event.data.text("outcome") == "skipped") return flights - bee
    return flights + (bee to flight.copy(home = true))
}

data class PlacedBee(
    val bee: HiveBee,
    val place: HivePlace,
    /** When it got there, in epoch milliseconds. */
    val since: Long?,
)

private val outStates = setOf("running", "probing", "in_team", "researching", "posting", "pottering")
private val doorStates = setOf("needs_you", "failed", "error")
private val backStates = setOf("done", "probe_changed")

private fun millis(raw: String?): Long? = raw?.let(::parseServerInstant)?.toEpochMilli()

fun placeOf(
    bee: HiveBee,
    flights: Map<String, Flight>,
    now: Long,
): PlacedBee {
    val at = millis(bee.updatedAt)
    val state = bee.state.lowercase()
    val flight = flights[bee.id]
    return when {
        state in outStates -> PlacedBee(bee, HivePlace.Out, at)
        flight != null && flight.aloft(now) -> PlacedBee(bee, HivePlace.Out, flight.left)
        state in doorStates -> PlacedBee(bee, HivePlace.Door, at)
        state in backStates && at != null && now - at < BACK_FOR_MILLIS -> PlacedBee(bee, HivePlace.Back, at)
        else -> PlacedBee(bee, HivePlace.Comb, at)
    }
}

/** Every bee in exactly one place. Just back: newest first. Resting: whoever leaves next first. */
fun hiveStage(
    bees: List<HiveBee>,
    flights: Map<String, Flight>,
    now: Long,
): Map<HivePlace, List<PlacedBee>> =
    bees
        .map { placeOf(it, flights, now) }
        .groupBy { it.place }
        .mapValues { (place, placed) ->
            when (place) {
                HivePlace.Back -> placed.sortedByDescending { it.since ?: 0 }
                HivePlace.Comb -> placed.sortedBy { millis(it.bee.nextRunAt) ?: Long.MAX_VALUE }
                else -> placed
            }
        }

/** The bee that leaves next: the soonest of all that are home, also one that is just back or needs you. */
fun nextOut(stage: Map<HivePlace, List<PlacedBee>>): HiveBee? =
    stage
        .filterKeys { it != HivePlace.Out }
        .values
        .flatten()
        .map { it.bee }
        .filter { millis(it.nextRunAt) != null }
        .minByOrNull { millis(it.nextRunAt) ?: Long.MAX_VALUE }

private fun plain(text: String?): String =
    text
        .orEmpty()
        .replace(Regex("[*_`#]+"), "")
        .replace(Regex("\\s+"), " ")
        .trim()

/** What a bee out working is on. While it runs, `text` can still be its previous result, so the title wins. */
fun doingLine(bee: HiveBee): String =
    plain(bee.automationTitle).ifEmpty { if (bee.state.lowercase() in outStates) plain(bee.text) else "" }.ifEmpty { "Working on it" }

fun resultLine(bee: HiveBee): String =
    plain(bee.text).ifEmpty {
        val title = plain(bee.automationTitle)
        when {
            bee.state.lowercase() in doorStates -> if (title.isEmpty()) "Its last job failed" else "$title failed"
            else -> title.ifEmpty { "Finished its last job" }
        }
    }

/** What the bee is for, in one line. */
fun jobLine(bee: HiveBee): String =
    bee.tagline
        ?.trim()
        ?.removeSuffix(".")
        .orEmpty()
        .ifEmpty {
            bee.description
                .orEmpty()
                .trim()
                .split('.', '!', '?', '\n')
                .first()
                .trim()
        }.ifEmpty { "Helps where it can" }

/** "in 25 min" within the hour, "21:58" today, "Thu 08:03" later. */
fun nextLine(
    bee: HiveBee,
    now: Long,
    zone: ZoneId = ZoneId.systemDefault(),
): String {
    val raw = bee.nextRunAt
    val at = millis(raw)
    if (raw == null || at == null) return if (bee.automations > 0) "Waits for a signal" else "Ready when you ask"
    if (at - now < 60_000) return "Any moment"
    if (at - now < 3_600_000) return relativeTime(raw, Instant.ofEpochMilli(now))
    val time = Instant.ofEpochMilli(at).atZone(zone)
    val today = Instant.ofEpochMilli(now).atZone(zone).toLocalDate()
    val pattern =
        when {
            time.toLocalDate() == today -> "HH:mm"
            time.toLocalDate() < today.plusDays(6) -> "EEE HH:mm"
            else -> "d MMM"
        }
    return DateTimeFormatter.ofPattern(pattern, Locale.UK).format(time)
}

/** "0:42", "1:02:05": a stopwatch, never negative. */
fun stopwatch(
    since: Long?,
    now: Long,
): String {
    if (since == null) return ""
    val total = ((now - since) / 1000).coerceAtLeast(0)
    val hours = total / 3600
    val minutes = total / 60 % 60
    return if (hours > 0) {
        String.format(Locale.US, "%d:%02d:%02d", hours, minutes, total % 60)
    } else {
        String.format(Locale.US, "%d:%02d", minutes, total % 60)
    }
}

/** Portraits of the built-in bees while `avatar` is unset; the same as the console's avatarFor picks. */
private val defaultPortraits =
    mapOf(
        "coordinator" to "s1-05",
        "home" to "s5-01",
        "scout" to "s2-01",
        "sentinel" to "s3-08",
        "archivist" to "s6-41",
        "planner" to "s3-32",
        "kitchen" to "s5-06",
        "media" to "s1-03",
        "homelab" to "s6-45",
        "worker" to "s2-02",
        "speaker" to "s5-16",
        "verifier" to "s2-33",
        "pip" to "s2-14",
        "home-assistant" to "s6-43",
        "postmaster" to "s6-32",
        "health" to "s3-17",
        "desktop" to "s5-57",
    )

fun beePortrait(
    id: String,
    avatar: String?,
): String? = avatar?.trim()?.takeIf { it.isNotEmpty() } ?: defaultPortraits[id]
