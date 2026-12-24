package org.biflok.android.feature.calendar

import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.DayOfWeek
import java.time.Duration
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.TextStyle
import java.time.temporal.TemporalAdjusters
import java.util.Locale

/*
 * Times: the server says every event in the person's own timezone, and reads a time sent without
 * an offset in the same zone. So the app works on the wall clock of those strings
 * ("2027-01-05T19:00:00+01:00" is 19:00 on 5 January), never on the phone's own timezone.
 */

/** The wall-clock moment an ISO string names by its own digits, or null. A plain date is its midnight. */
fun wallOf(iso: String?): LocalDateTime? {
    if (iso.isNullOrBlank() || iso.length < 10) return null
    return runCatching {
        if (iso.length == 10) {
            LocalDate.parse(iso).atStartOfDay()
        } else {
            LocalDateTime.parse(iso.take(19).let { if (it.length == 16) "$it:00" else it })
        }
    }.getOrNull()
}

/** An event's two wall moments; an end missing or not after the start is the start (a day for all-day). */
fun spanOf(event: CalendarEventDto): Pair<LocalDateTime, LocalDateTime>? {
    val start = wallOf(event.start) ?: return null
    var end = wallOf(event.end)
    if (end == null || !end.isAfter(start)) end = if (event.allDay) start.plusDays(1) else start
    return start to end
}

fun eventKey(event: CalendarEventDto): String = "${event.uid ?: event.href ?: "?"}|${event.start.orEmpty()}"

/** Today in the person's zone. */
fun todayIn(zone: String?): LocalDate = LocalDate.now(zoneOf(zone))

fun nowIn(zone: String?): LocalDateTime = LocalDateTime.now(zoneOf(zone))

private fun zoneOf(zone: String?): ZoneId = runCatching { ZoneId.of(zone ?: "UTC") }.getOrDefault(ZoneId.systemDefault())

/** The events that touch one day, all-day ones first, then by start. */
fun eventsOn(
    events: List<CalendarEventDto>,
    day: LocalDate,
): List<CalendarEventDto> {
    val open = day.atStartOfDay()
    val close = open.plusDays(1)
    return events
        .filter { event ->
            val (start, end) = spanOf(event) ?: return@filter false
            start.isBefore(close) && (end.isAfter(open) || (end == start && !start.isBefore(open)))
        }.sortedWith(compareBy<CalendarEventDto>({ !it.allDay }, { wallOf(it.start) }, { it.summary.orEmpty() }))
}

/** The keys of timed events that overlap another one. */
fun conflicting(events: List<CalendarEventDto>): Set<String> {
    val timed =
        events
            .filter { !it.allDay }
            .mapNotNull { event -> spanOf(event)?.let { event to it } }
            .sortedBy { it.second.first }
    val found = mutableSetOf<String>()
    for (i in timed.indices) {
        var j = i + 1
        while (j < timed.size && timed[j].second.first.isBefore(timed[i].second.second)) {
            if (timed[j].second.second.isAfter(timed[i].second.first) && timed[j].second.first != timed[j].second.second) {
                found += eventKey(timed[i].first)
                found += eventKey(timed[j].first)
            }
            j++
        }
    }
    return found
}

/** One timed event as the day timeline draws it: minutes from midnight and its column among overlaps. */
data class Placed(
    val event: CalendarEventDto,
    val top: Int,
    val height: Int,
    val column: Int,
    val columns: Int,
)

fun layoutDay(
    events: List<CalendarEventDto>,
    day: LocalDate,
    minimum: Int = 20,
): List<Placed> {
    val open = day.atStartOfDay()

    data class Item(
        val event: CalendarEventDto,
        val top: Int,
        val bottom: Int,
    )
    val timed =
        events
            .filter { !it.allDay }
            .mapNotNull { event ->
                val (start, end) = spanOf(event) ?: return@mapNotNull null
                val top =
                    Duration
                        .between(open, start)
                        .toMinutes()
                        .coerceAtLeast(0)
                        .toInt()
                val stop = if (Duration.between(start, end).toMinutes() < minimum) start.plusMinutes(minimum.toLong()) else end
                val bottom =
                    Duration
                        .between(open, stop)
                        .toMinutes()
                        .coerceAtMost(1440)
                        .toInt()
                if (top >= 1440 || bottom <= 0) null else Item(event, top, bottom)
            }.sortedWith(compareBy<Item>({ it.top }, { -it.bottom }))
    val placed = mutableListOf<Placed>()
    var cluster = mutableListOf<Pair<Item, Int>>()
    var clusterEnd = -1

    fun flush() {
        val columns = (cluster.maxOfOrNull { it.second } ?: 0) + 1
        cluster.forEach { (item, column) ->
            placed += Placed(item.event, item.top, (item.bottom - item.top).coerceAtLeast(minimum), column, columns)
        }
        cluster = mutableListOf()
    }
    for (item in timed) {
        if (item.top >= clusterEnd && cluster.isNotEmpty()) flush()
        val ends = mutableMapOf<Int, Int>()
        cluster.forEach { (other, column) -> ends[column] = maxOf(ends[column] ?: -1, other.bottom) }
        val column = (0 until ends.size).firstOrNull { (ends[it] ?: -1) <= item.top } ?: ends.size
        cluster += item to column
        clusterEnd = maxOf(clusterEnd, item.bottom)
    }
    if (cluster.isNotEmpty()) flush()
    return placed
}

private val CLOCK: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm")

fun clockOf(moment: LocalDateTime): String = moment.format(CLOCK)

fun shortDate(day: LocalDate): String = "${day.dayOfMonth} ${day.month.getDisplayName(TextStyle.SHORT, Locale.ENGLISH)}"

fun longDate(day: LocalDate): String =
    "${day.dayOfWeek.getDisplayName(TextStyle.FULL, Locale.ENGLISH)} ${day.dayOfMonth} " +
        day.month.getDisplayName(TextStyle.FULL, Locale.ENGLISH)

fun monthTitle(day: LocalDate): String = "${day.month.getDisplayName(TextStyle.FULL, Locale.ENGLISH)} ${day.year}"

/** "09:00–10:30", "All day", or "All day · 3 days". */
fun timeLabel(event: CalendarEventDto): String {
    val (start, end) = spanOf(event) ?: return ""
    if (event.allDay) {
        val days = Duration.between(start, end).toDays()
        return if (days > 1) "All day · $days days" else "All day"
    }
    if (end == start) return clockOf(start)
    return if (start.toLocalDate() == end.minusSeconds(1).toLocalDate()) {
        "${clockOf(start)}–${clockOf(end)}"
    } else {
        "${clockOf(start)} – ${shortDate(end.toLocalDate())} ${clockOf(end)}"
    }
}

fun durationLabel(minutes: Int): String {
    if (minutes < 60) return "$minutes min"
    val hours = minutes / 60
    val rest = minutes % 60
    return if (rest == 0) "$hours h" else "$hours h $rest min"
}

/** "in 25 min", "in 3 h", "now", or null for something already over. */
fun untilLabel(
    now: LocalDateTime,
    event: CalendarEventDto,
): String? {
    val (start, end) = spanOf(event) ?: return null
    if (!start.isAfter(now) && now.isBefore(end)) return "now"
    val minutes = Duration.between(now, start).toMinutes()
    return when {
        minutes < 0 -> null
        minutes < 60 -> "in $minutes min"
        minutes < 60 * 24 -> "in ${(minutes + 30) / 60} h"
        else -> "in ${(minutes + 720) / 1440} days"
    }
}

fun mondayOf(day: LocalDate): LocalDate = day.with(TemporalAdjusters.previousOrSame(DayOfWeek.MONDAY))

/** The 42 days a month grid shows, from the Monday on or before the first. */
fun monthGrid(day: LocalDate): List<LocalDate> {
    val first = mondayOf(day.withDayOfMonth(1))
    return (0 until 42).map { first.plusDays(it.toLong()) }
}

// --- Repeat and alert choices -------------------------------------------------------------------

data class Choice(
    val value: String,
    val label: String,
)

val REPEAT_CHOICES =
    listOf(
        Choice("", "Does not repeat"),
        Choice("FREQ=DAILY", "Every day"),
        Choice("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", "Every weekday"),
        Choice("FREQ=WEEKLY", "Every week"),
        Choice("FREQ=WEEKLY;INTERVAL=2", "Every other week"),
        Choice("FREQ=MONTHLY", "Every month"),
        Choice("FREQ=YEARLY", "Every year"),
    )

val ALARM_CHOICES =
    listOf(
        Choice("", "No alert"),
        Choice("0", "At the start"),
        Choice("5", "5 minutes before"),
        Choice("10", "10 minutes before"),
        Choice("15", "15 minutes before"),
        Choice("30", "30 minutes before"),
        Choice("60", "1 hour before"),
        Choice("1440", "1 day before"),
    )

private val DAY_NAMES =
    mapOf(
        "MO" to "Monday",
        "TU" to "Tuesday",
        "WE" to "Wednesday",
        "TH" to "Thursday",
        "FR" to "Friday",
        "SA" to "Saturday",
        "SU" to "Sunday",
    )

/** A rule in words: "Every week on Tuesday", "Every 2 months", or the rule itself. */
fun repeatLabel(rule: String?): String? {
    if (rule.isNullOrBlank()) return null
    REPEAT_CHOICES.firstOrNull { it.value.isNotEmpty() && it.value.equals(rule, ignoreCase = true) }?.let { return it.label }
    val parts =
        rule
            .uppercase()
            .split(";")
            .mapNotNull { part ->
                val pieces = part.split("=", limit = 2)
                if (pieces.size == 2) pieces[0] to pieces[1] else null
            }.toMap()
    val unit = mapOf("DAILY" to "day", "WEEKLY" to "week", "MONTHLY" to "month", "YEARLY" to "year")[parts["FREQ"]] ?: return rule
    val every = parts["INTERVAL"]?.toIntOrNull() ?: 1
    var words = if (every > 1) "Every $every ${unit}s" else "Every $unit"
    parts["BYDAY"]?.let { days ->
        words +=
            " on " +
            days.split(",").joinToString(", ") { code -> DAY_NAMES[code.trimStart('-', '+', '0', '1', '2', '3', '4', '5')] ?: code }
    }
    parts["COUNT"]?.let { words += ", $it times" }
    return words
}

fun alarmLabel(minutes: Int?): String? {
    if (minutes == null) return null
    return ALARM_CHOICES.firstOrNull { it.value == minutes.toString() }?.label ?: "${durationLabel(minutes)} before"
}

// --- The editor form and the bodies it sends --------------------------------------------------------

data class EventForm(
    val title: String = "",
    val allDay: Boolean = false,
    val startDate: LocalDate = LocalDate.now(),
    val startTime: LocalTime = LocalTime.of(9, 0),
    val endDate: LocalDate = LocalDate.now(),
    val endTime: LocalTime = LocalTime.of(10, 0),
    val location: String = "",
    val description: String = "",
    val repeat: String = "",
    val alarm: String = "10",
    /** The calendar a new event goes into; empty for the default one. */
    val calendar: String = "",
) {
    val start: LocalDateTime get() = startDate.atTime(startTime)
    val end: LocalDateTime get() = endDate.atTime(endTime)

    /** True when the title is set and the end does not come before the start. */
    val valid: Boolean get() = title.isNotBlank() && (if (allDay) !endDate.isBefore(startDate) else end.isAfter(start))

    /** Move the start, keeping the length, as calendars do. */
    fun withStart(
        date: LocalDate = startDate,
        time: LocalTime = startTime,
    ): EventForm {
        val length = Duration.between(start, end)
        val moved = date.atTime(time).plus(length)
        return copy(
            startDate = date,
            startTime = time,
            endDate = moved.toLocalDate(),
            endTime = if (allDay) endTime else moved.toLocalTime(),
        )
    }
}

/** A blank form starting at a wall moment, an hour long (or a whole day). */
fun blankForm(
    start: LocalDateTime,
    allDay: Boolean = false,
): EventForm {
    val end = if (allDay) start else start.plusHours(1)
    return EventForm(
        allDay = allDay,
        startDate = start.toLocalDate(),
        startTime = start.toLocalTime().withSecond(0).withNano(0),
        endDate = end.toLocalDate(),
        endTime = end.toLocalTime().withSecond(0).withNano(0),
        alarm = if (allDay) "" else "10",
    )
}

/** The form for an event. An all-day end shows as the last day, not the day after. */
fun formOf(event: CalendarEventDto): EventForm {
    val (start, end) = spanOf(event) ?: (LocalDate.now().atTime(9, 0) to LocalDate.now().atTime(10, 0))
    val last = if (event.allDay) end.minusDays(1) else end
    return EventForm(
        title = event.summary.orEmpty(),
        allDay = event.allDay,
        startDate = start.toLocalDate(),
        startTime = if (event.allDay) LocalTime.of(9, 0) else start.toLocalTime(),
        endDate = maxOf(last, start).toLocalDate(),
        endTime = if (event.allDay) LocalTime.of(10, 0) else end.toLocalTime(),
        location = event.location.orEmpty(),
        description = event.description.orEmpty(),
        repeat = event.rrule.orEmpty(),
        alarm = event.alarmMinutes?.toString().orEmpty(),
        calendar = event.calendar.orEmpty(),
    )
}

fun formOf(draft: EventDraftDto): EventForm =
    formOf(
        CalendarEventDto(
            summary = draft.title,
            start = draft.start,
            end = draft.end,
            allDay = draft.allDay,
            location = draft.location,
            description = draft.description,
            rrule = draft.repeat,
        ),
    ).copy(alarm = if (draft.allDay) "" else "10")

private val LOCAL: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm")

/** The moments a form names as the server reads them: dates (end = the day after) or wall times. */
fun formSpan(form: EventForm): Pair<String, String>? {
    if (form.allDay) {
        val last = if (form.endDate.isBefore(form.startDate)) form.startDate else form.endDate
        return form.startDate.toString() to last.plusDays(1).toString()
    }
    if (!form.end.isAfter(form.start)) return null
    return form.start.format(LOCAL) to form.end.format(LOCAL)
}

fun createRequest(form: EventForm): NewEventRequest? {
    val (start, end) = formSpan(form) ?: return null
    if (form.title.isBlank()) return null
    return NewEventRequest(
        title = form.title.trim(),
        start = start,
        end = end,
        allDay = form.allDay,
        location = form.location.trim().ifEmpty { null },
        description = form.description.trim().ifEmpty { null },
        repeat = form.repeat.ifEmpty { null },
        alarmMinutes = form.alarm.toIntOrNull(),
        calendar = form.calendar.ifEmpty { null },
    )
}

/** The PUT body: only what changed from the event, plus who it is. Null when the form is not valid. */
fun changeBody(
    event: CalendarEventDto,
    form: EventForm,
): JsonObject? {
    val href = event.href ?: return null
    val span = formSpan(form) ?: return null
    if (form.title.isBlank()) return null
    val before = formOf(event)
    val beforeSpan = formSpan(before)
    return buildJsonObject {
        put("href", href)
        event.uid?.let { put("uid", it) }
        if (form.title.trim() != before.title) put("title", form.title.trim())
        if (form.allDay != before.allDay || span != beforeSpan) {
            put("start", span.first)
            put("end", span.second)
            if (form.allDay != before.allDay) put("all_day", form.allDay)
            if (event.recurring && event.start != null) put("occurrence_start", event.start)
        }
        if (form.location.trim() != before.location) put("location", form.location.trim())
        if (form.description.trim() != before.description) put("description", form.description.trim())
        if (form.repeat != before.repeat) put("repeat", form.repeat)
        if (form.alarm != before.alarm) put("alarm_minutes", form.alarm.toIntOrNull()?.let { JsonPrimitive(it) } ?: JsonNull)
    }
}

/** True when a change body changes something beyond naming the event. */
fun changesSomething(body: JsonObject): Boolean = body.keys.any { it != "href" && it != "uid" }

/** A new start with no end keeps the event's length. */
private fun movedEnd(
    event: CalendarEventDto,
    start: String?,
): String? {
    val moved = wallOf(start) ?: return event.end
    val (from, to) = spanOf(event) ?: return event.end
    val end = moved.plus(java.time.Duration.between(from, to))
    return if (start!!.length == 10) end.toLocalDate().toString() else end.toString()
}

/** A proposal's changes applied to its event, as a PUT body; null when nothing would change. */
fun proposalBody(
    event: CalendarEventDto,
    changes: EventChangesDto,
): JsonObject? {
    val draft =
        event.copy(
            summary = changes.title ?: event.summary,
            start = changes.start ?: event.start,
            end = changes.end ?: movedEnd(event, changes.start),
            allDay = changes.allDay ?: event.allDay,
            location = changes.location ?: event.location,
            description = changes.description ?: event.description,
        )
    val keepAlarm = formOf(draft).copy(alarm = formOf(event).alarm)
    return changeBody(event, keepAlarm)?.takeIf(::changesSomething)
}

/** A calendar colour such as #0082c9 as an ARGB long; null when it is not one. */
fun colorOf(hex: String?): Long? {
    val value = hex?.trim()?.removePrefix("#") ?: return null
    if (value.length < 6 || !value.take(6).all { it.isDigit() || it.lowercaseChar() in 'a'..'f' }) return null
    return 0xFF000000L or value.take(6).toLong(16)
}

/** The calendars a new event may go into: shown and writable, the default first. */
fun writableCalendars(
    calendars: List<CalendarInfoDto>,
    defaultUrl: String?,
): List<CalendarInfoDto> = calendars.filter { it.writable && it.shown }.sortedByDescending { it.url == defaultUrl }

/** Show or hide one calendar; the calendar for new events stays shown. */
fun toggleShown(
    list: CalendarListDto,
    url: String,
): CalendarListDto = list.copy(calendars = list.calendars.map { if (it.url == url && !it.default) it.copy(shown = !it.shown) else it })

/** Make one writable calendar the one new events go into, and show it. */
fun chooseDefault(
    list: CalendarListDto,
    url: String,
): CalendarListDto {
    val target = list.calendars.firstOrNull { it.url == url } ?: return list
    if (!target.writable) return list
    return CalendarListDto(
        default = url,
        calendars = list.calendars.map { it.copy(default = it.url == url, shown = it.shown || it.url == url) },
    )
}

fun selectionOf(list: CalendarListDto) =
    CalendarSelectionRequest(
        shown =
            list.calendars
                .filter {
                    it.shown
                }.map { it.url },
        default = list.default,
    )

/** "10 minutes before", "1 hour before". */
fun leadLabel(minutes: Int): String =
    when {
        minutes < 60 || minutes % 60 != 0 -> "$minutes minutes before"
        minutes == 60 -> "1 hour before"
        else -> "${minutes / 60} hours before"
    }

/** Whether a clock text such as 07:30 is valid. */
fun validClock(value: String): Boolean = Regex("^([01][0-9]|2[0-3]):[0-5][0-9]$").matches(value)
