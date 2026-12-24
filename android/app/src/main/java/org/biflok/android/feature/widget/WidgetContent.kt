package org.biflok.android.feature.widget

import org.biflok.android.core.ui.parseServerInstant
import org.biflok.android.feature.calendar.EventsPageDto
import org.biflok.android.feature.calendar.clockOf
import org.biflok.android.feature.calendar.colorOf
import org.biflok.android.feature.calendar.eventKey
import org.biflok.android.feature.calendar.shortDate
import org.biflok.android.feature.calendar.spanOf
import org.biflok.android.feature.health.HealthOverviewDto
import org.biflok.android.feature.health.healthNumber
import org.biflok.android.feature.hive.HiveBee
import org.biflok.android.feature.hive.beeActivityLine
import org.biflok.android.feature.mailtriage.MailMessageSummaryDto
import org.biflok.android.feature.me.MeScheduleDto
import org.biflok.android.feature.messages.ConversationListDto
import org.biflok.android.feature.messages.othersIn
import org.biflok.android.feature.research.ResearchSummaryDto
import org.biflok.android.feature.research.researchStatusText
import org.biflok.android.feature.today.BoardMail
import org.biflok.android.feature.today.BoardTeamRunDto
import org.biflok.android.feature.today.DesktopSessionDto
import org.biflok.android.feature.today.JobDto
import org.biflok.android.feature.today.MeOverviewDto
import org.biflok.android.feature.today.TodayRepository
import org.biflok.android.feature.today.activeBees
import org.biflok.android.feature.today.isResearchLive
import org.biflok.android.feature.today.remainingEvents
import org.biflok.android.feature.today.teamRunLine
import java.net.URLEncoder
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.TextStyle
import java.util.Locale
import kotlin.math.roundToInt

/*
 * What each widget shows, from the same server answers the screens use. Times are clock times and
 * dates, never "5 min ago": a widget can stay on the home screen for a long while between updates.
 */

private const val MAX_ROWS = 12
private const val CALENDAR_DAYS = 7L
private const val MAX_EVENTS = 24

fun weekdayDate(day: LocalDate): String = "${day.dayOfWeek.getDisplayName(TextStyle.SHORT, Locale.ENGLISH)} ${shortDate(day)}"

/** "14:05" today, "Mon 21 Dec" on other days. */
fun widgetTime(
    raw: String?,
    now: Instant,
    zone: ZoneId = ZoneId.systemDefault(),
): String {
    val moment = parseServerInstant(raw.orEmpty())?.atZone(zone)?.toLocalDateTime() ?: return ""
    return if (moment.toLocalDate() == now.atZone(zone).toLocalDate()) clockOf(moment) else weekdayDate(moment.toLocalDate())
}

private fun plural(
    count: Int,
    one: String,
    many: String = one + "s",
): String = "$count ${if (count == 1) one else many}"

private fun oneLine(text: String?): String =
    text
        .orEmpty()
        .replace(Regex("\\s+"), " ")
        .trim()
        .take(160)

fun mailMessageLink(
    accountId: Long,
    folder: String,
    uid: Long,
): String = "biflok://mail/$accountId/${URLEncoder.encode(folder, "UTF-8").replace("+", "%20")}/$uid"

// ── Mail ────────────────────────────────────────────────────────────────────────────────────────

/** The inboxes of all accounts as one list, newest first. */
fun mailSnapshot(
    inboxes: Map<Long, List<MailMessageSummaryDto>>,
    now: Instant,
    zone: ZoneId = ZoneId.systemDefault(),
): WidgetSnapshot {
    val messages =
        inboxes
            .flatMap { (account, messages) -> messages.map { account to it } }
            .sortedByDescending { (_, message) -> parseServerInstant(message.date.orEmpty()) ?: Instant.MIN }
            .take(MAX_ROWS)
    val unread = messages.count { it.second.unread }
    return WidgetSnapshot(
        headline =
            when {
                messages.isEmpty() -> ""
                unread == 0 -> "All read"
                // Only the newest messages are loaded, so a full page of unread mail may hide more.
                unread == MAX_ROWS -> "$unread+ unread"
                else -> "$unread unread"
            },
        rows =
            messages.map { (account, message) ->
                WidgetRow(
                    title = sender(message.fromName, message.fromAddr),
                    detail = oneLine(message.subject).ifEmpty { "No subject" },
                    trailing = widgetTime(message.date, now, zone),
                    link = mailMessageLink(account, message.folder.ifEmpty { "INBOX" }, message.uid),
                    strong = message.unread,
                    tone = if (message.triage?.important == true) WidgetTone.Attention else WidgetTone.Normal,
                )
            },
    )
}

fun importantMailSnapshot(
    mail: List<BoardMail>,
    importantToday: Int?,
    now: Instant,
    zone: ZoneId = ZoneId.systemDefault(),
): WidgetSnapshot =
    WidgetSnapshot(
        headline = importantToday?.let { "$it in 24 h" }.orEmpty(),
        rows =
            mail.map { entry ->
                val uid = entry.item.uid
                WidgetRow(
                    title = sender(entry.item.fromName, entry.item.fromAddr),
                    detail = oneLine(entry.item.subject).ifEmpty { "No subject" },
                    trailing = widgetTime(entry.item.receivedAt, now, zone),
                    link =
                        if (entry.accountId != null && uid != null) {
                            mailMessageLink(entry.accountId, entry.folder, uid)
                        } else {
                            "biflok://mail-triage/items/${entry.item.id}"
                        },
                    strong = true,
                )
            },
    )

private fun sender(
    name: String?,
    address: String?,
): String = oneLine(name).ifEmpty { oneLine(address) }.ifEmpty { "Unknown sender" }

// ── Calendar and reminders ──────────────────────────────────────────────────────────────────────

/**
 * The week from every shown calendar. An event that runs for days has a row on each of them, so it
 * moves on by itself at midnight; the shared key makes the widget draw it once.
 */
fun calendarSnapshot(
    page: EventsPageDto,
    now: Instant,
): WidgetSnapshot {
    val zone = runCatching { ZoneId.of(page.timezone) }.getOrDefault(ZoneId.systemDefault())
    val wall = now.atZone(zone).toLocalDateTime()
    val calendars = page.calendars.associateBy { it.url }
    val rows =
        (0 until CALENDAR_DAYS).flatMap { offset ->
            val day = wall.toLocalDate().plusDays(offset)
            remainingEvents(page.events, day, wall).mapNotNull { event ->
                val (start, end) = spanOf(event) ?: return@mapNotNull null
                val nextDay = day.plusDays(1).atStartOfDay()
                val wholeDay = event.allDay || (start.toLocalDate() < day && end >= nextDay)
                val calendar = calendars[event.calendar]
                WidgetRow(
                    title = oneLine(event.summary).ifEmpty { "Untitled event" },
                    detail = listOf(oneLine(calendar?.name), oneLine(event.location)).filter { it.isNotEmpty() }.joinToString(),
                    trailing =
                        when {
                            wholeDay -> "All day"
                            start.toLocalDate() < day -> "until ${clockOf(end)}"
                            else -> clockOf(start)
                        },
                    link = "biflok://calendar/$day",
                    day = day.toString(),
                    expiresAt = minOf(end, nextDay).atZone(zone).toInstant().toEpochMilli(),
                    key = "${eventKey(event)}|${event.calendar.orEmpty()}",
                    color = colorOf(calendar?.color),
                )
            }
        }
    // The limit counts events, not rows: a long event must not push the other calendars out.
    val kept =
        rows
            .mapNotNull { it.key }
            .distinct()
            .take(MAX_EVENTS)
            .toSet()
    return WidgetSnapshot(rows = rows.filter { it.key in kept }, zone = zone.id)
}

/** Reminders already queued plus the next run of each scheduled one. */
fun remindersSnapshot(
    jobs: List<JobDto>,
    schedules: List<MeScheduleDto>,
    now: Instant,
    zone: ZoneId = ZoneId.systemDefault(),
): WidgetSnapshot {
    val queued = TodayRepository.upcomingReminders(jobs, now).map { Triple(it.message, it.dueAt, false) }
    val scheduled =
        schedules
            .filter { it.enabled && !it.calendarManaged && it.kind.equals("reminder", ignoreCase = true) }
            .map { Triple(it.message.ifBlank { it.title }, it.nextRunAt.orEmpty(), it.rrule != null) }
    val rows =
        (queued + scheduled)
            .mapNotNull { (text, due, repeats) ->
                val instant = parseServerInstant(due)?.takeIf { !it.isBefore(now) } ?: return@mapNotNull null
                val moment = instant.atZone(zone).toLocalDateTime()
                WidgetRow(
                    title = oneLine(text).ifEmpty { "Reminder" },
                    detail = if (repeats) "Repeats" else "",
                    trailing = clockOf(moment),
                    link = WidgetKind.Reminders.link,
                    day = moment.toLocalDate().toString(),
                    expiresAt = instant.toEpochMilli(),
                )
            }.sortedBy { it.expiresAt }
            .distinctBy { it.title to it.expiresAt }
            .take(MAX_ROWS)
    return WidgetSnapshot(rows = rows, zone = zone.id)
}

// ── Overview ────────────────────────────────────────────────────────────────────────────────────

/** Null counts are ones this person may not see or the server could not answer. */
fun overviewSnapshot(
    overview: MeOverviewDto,
    importantMail: Int?,
    unreadMessages: Int?,
    now: Instant,
    zone: ZoneId = ZoneId.systemDefault(),
): WidgetSnapshot {
    val today = overview.today
    val lab = overview.lab
    val weather = overview.weather
    val stats =
        buildList {
            importantMail?.let { add(WidgetStat("$it", "Important", WidgetKind.ImportantMail.link)) }
            unreadMessages?.let { add(WidgetStat("$it", "Messages", WidgetKind.Messages.link)) }
            today?.let {
                add(WidgetStat("${it.remindersDueToday}", "Reminders", WidgetKind.Reminders.link))
                add(WidgetStat("${it.packagesOnWay}", "Packages", WidgetKind.Overview.link))
            }
        }
    val rows =
        buildList {
            today?.nextEvent?.let { event ->
                val start = parseServerInstant(event.start.orEmpty())
                add(
                    WidgetRow(
                        title = oneLine(event.summary).ifEmpty { "Untitled event" },
                        detail = "Next event",
                        trailing = widgetTime(event.start, now, zone),
                        link = WidgetKind.Calendar.link,
                        strong = true,
                        expiresAt = start?.plus(Duration.ofMinutes(30))?.toEpochMilli(),
                    ),
                )
            }
            today?.nextReminder?.let { reminder ->
                add(
                    WidgetRow(
                        title = oneLine(reminder.summary).ifEmpty { "Reminder" },
                        detail = "Next reminder",
                        trailing = widgetTime(reminder.start, now, zone),
                        link = WidgetKind.Reminders.link,
                        expiresAt = parseServerInstant(reminder.start.orEmpty())?.toEpochMilli(),
                    ),
                )
            }
            lab?.top?.forEach { item ->
                add(WidgetRow(oneLine(item.title), "Lab", link = WidgetKind.Overview.link, tone = WidgetTone.Attention))
            }
            today?.pendingSuggestions?.takeIf { it > 0 }?.let {
                add(WidgetRow(plural(it, "memory", "memories") + " to review", link = "biflok://memories"))
            }
        }
    return WidgetSnapshot(
        headline =
            weather
                ?.let { listOfNotNull(it.tempC?.let { temp -> "${temp.roundToInt()}°" }, oneLine(it.summary).ifEmpty { null }) }
                ?.joinToString(" ")
                .orEmpty(),
        stats = stats,
        rows = rows,
    )
}

// ── Hive ────────────────────────────────────────────────────────────────────────────────────────

fun hiveSnapshot(bees: List<HiveBee>): WidgetSnapshot {
    val active = activeBees(bees)
    val waiting = active.count { needsPerson(it) }
    return WidgetSnapshot(
        headline =
            when {
                waiting > 0 -> "$waiting ${if (waiting == 1) "needs" else "need"} you"
                active.isEmpty() -> ""
                else -> "${active.size} working"
            },
        rows =
            active.take(MAX_ROWS).map { bee ->
                WidgetRow(
                    title = bee.name.ifBlank { bee.id },
                    detail = oneLine(beeActivityLine(bee)),
                    link = "biflok://bee/${URLEncoder.encode(bee.id, "UTF-8")}",
                    strong = needsPerson(bee),
                    tone = if (needsPerson(bee)) WidgetTone.Attention else WidgetTone.Live,
                )
            },
    )
}

private fun needsPerson(bee: HiveBee): Boolean = bee.state.lowercase() in setOf("needs_you", "failed", "error")

fun researchSnapshot(
    reports: List<ResearchSummaryDto>,
    runs: List<BoardTeamRunDto>,
    now: Instant,
    zone: ZoneId = ZoneId.systemDefault(),
): WidgetSnapshot {
    val live = reports.count(::isResearchLive) + runs.count { it.isLive }
    val rows =
        reports.map { report ->
            report.createdAt to
                WidgetRow(
                    title = oneLine(report.question),
                    detail = researchStatusText(report.status),
                    trailing = widgetTime(report.finishedAt ?: report.createdAt, now, zone),
                    link = "biflok://research/${report.id}",
                    tone = if (isResearchLive(report)) WidgetTone.Live else WidgetTone.Normal,
                )
        } +
            runs.map { run ->
                run.createdAt.orEmpty() to
                    WidgetRow(
                        title = oneLine(run.question),
                        detail = teamRunLine(run),
                        trailing = widgetTime(run.finishedAt ?: run.createdAt, now, zone),
                        link = "biflok://team-run/${run.id}",
                        tone = if (run.isLive) WidgetTone.Live else WidgetTone.Normal,
                    )
            }
    return WidgetSnapshot(
        headline = if (live > 0) "$live running" else "",
        rows =
            rows
                .sortedWith(
                    compareByDescending<Pair<String, WidgetRow>> { it.second.tone == WidgetTone.Live }
                        .thenByDescending { parseServerInstant(it.first) ?: Instant.MIN },
                ).map { it.second }
                .take(MAX_ROWS),
    )
}

fun messagesSnapshot(
    list: ConversationListDto,
    now: Instant,
    zone: ZoneId = ZoneId.systemDefault(),
): WidgetSnapshot =
    WidgetSnapshot(
        headline =
            when {
                list.unread > 0 -> "${list.unread} unread"
                list.conversations.isEmpty() -> ""
                else -> "All read"
            },
        rows =
            list.conversations.take(MAX_ROWS).map { conversation ->
                WidgetRow(
                    title = othersIn(conversation.members, list.viewer),
                    detail = oneLine(conversation.lastMessage?.excerpt).ifEmpty { oneLine(conversation.subject) },
                    trailing = widgetTime(conversation.lastMessageAt, now, zone),
                    link = "biflok://board/messages/${conversation.id}",
                    strong = conversation.unread > 0,
                )
            },
    )

// ── Health and desktop ──────────────────────────────────────────────────────────────────────────

fun healthSnapshot(overview: HealthOverviewDto): WidgetSnapshot {
    val today = overview.today
    val link = WidgetKind.Health.link
    return WidgetSnapshot(
        stats =
            listOfNotNull(
                today.steps?.let { WidgetStat(healthNumber(it), "Steps", link) },
                today.kcalIn?.let {
                    val target = today.kcalTarget?.let { goal -> " of ${healthNumber(goal)}" }.orEmpty()
                    WidgetStat(healthNumber(it), "kcal$target", link)
                },
                today.protein?.let { WidgetStat("${healthNumber(it)} g", "Protein", link) },
                today.weight?.let { WidgetStat("${healthNumber(it)} kg", "Weight", link) },
                today.sleepScore?.let { WidgetStat(healthNumber(it), "Sleep score", link) },
            ),
        rows =
            overview.goals.filter { it.status == "active" }.take(MAX_ROWS).map { goal ->
                WidgetRow(
                    title = oneLine(goal.title),
                    detail = "Goal",
                    trailing = goal.progressPct?.let { "${it.roundToInt()}%" }.orEmpty(),
                    link = link,
                )
            },
    )
}

fun desktopSnapshot(sessions: List<DesktopSessionDto>): WidgetSnapshot =
    WidgetSnapshot(
        headline = if (sessions.isEmpty()) "" else "${sessions.size} connected",
        rows =
            sessions.take(MAX_ROWS).map { session ->
                WidgetRow(
                    title = listOf(session.personName, session.platform).filter { it.isNotBlank() }.joinToString(" · ").ifEmpty { "PC" },
                    detail =
                        when {
                            session.busy -> "Desktop Bee is working"
                            !session.activeApp.isNullOrBlank() -> oneLine(session.activeApp)
                            else -> "Idle"
                        },
                    link = "biflok://desktop/${URLEncoder.encode(session.id, "UTF-8")}",
                    tone = if (session.busy) WidgetTone.Live else WidgetTone.Normal,
                )
            },
    )
