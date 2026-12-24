package org.biflok.android.feature.today

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.CalendarMonth
import androidx.compose.material.icons.outlined.Groups
import androidx.compose.material.icons.outlined.Mail
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.SectionTitle
import org.biflok.android.core.ui.relativeTime
import org.biflok.android.core.ui.theme.LocalBiflokColors
import org.biflok.android.feature.calendar.CalendarEventDto
import org.biflok.android.feature.calendar.CalendarInfoDto
import org.biflok.android.feature.calendar.EventsPageDto
import org.biflok.android.feature.calendar.clockOf
import org.biflok.android.feature.calendar.colorOf
import org.biflok.android.feature.calendar.eventKey
import org.biflok.android.feature.calendar.longDate
import org.biflok.android.feature.calendar.spanOf
import org.biflok.android.feature.hive.HiveBee
import org.biflok.android.feature.hive.beeActivityLine
import org.biflok.android.feature.hive.beePortrait
import org.biflok.android.feature.mailtriage.senderInitials
import org.biflok.android.feature.research.ResearchSummaryDto
import org.biflok.android.feature.research.researchStatusText
import org.biflok.android.feature.research.researchStepIndex
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.format.TextStyle
import java.util.Locale

/** Where the board's rows and headers lead. */
data class BoardActions(
    val onRetry: () -> Unit = {},
    val onOpenBee: (String) -> Unit = {},
    val onOpenMailbox: () -> Unit = {},
    val onOpenMail: (BoardMail) -> Unit = {},
    val onReviewMail: () -> Unit = {},
    val onSetUpMail: () -> Unit = {},
    val onOpenCalendar: (LocalDate?, CalendarEventDto?) -> Unit = { _, _ -> },
    val onOpenResearchList: () -> Unit = {},
    val onOpenResearch: (Int) -> Unit = {},
    val onOpenTeams: () -> Unit = {},
    val onOpenTeamRun: (Long) -> Unit = {},
)

private const val MAX_BEES = 5
private const val MAX_EVENTS = 6
private const val RESEARCH_STEPS = 4

private fun count(
    value: Int,
    one: String,
    many: String,
): String = "$value ${if (value == 1) one else many}"

// ── Bees ────────────────────────────────────────────────────────────────────────────────────────

/** The bees at work inside the Hive card, and the resting ones as a row of small portraits. */
@Composable
internal fun BoardBees(
    bees: List<HiveBee>,
    serverOrigin: String?,
    onOpenBee: (String) -> Unit,
    onOpenHive: () -> Unit,
) {
    val busy = activeBees(bees)
    val resting = bees - busy.toSet()
    Column(Modifier.fillMaxWidth().testTag("board_bees"), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        busy.take(MAX_BEES).forEach { bee ->
            BoardRow(onClick = { onOpenBee(bee.id) }, tag = "board_bee_${bee.id}") {
                BeeAvatar(
                    bee.name,
                    beePortrait(bee.id, bee.avatar),
                    bee.accent,
                    serverOrigin,
                    Modifier.clearAndSetSemantics {},
                    size = 44.dp,
                )
                BoardText(
                    title = bee.name.ifBlank { bee.id },
                    detail = beeActivityLine(bee),
                    detailColor = if (bee.state.equals("needs_you", ignoreCase = true)) LocalBiflokColors.current.warn else null,
                )
            }
        }
        if (busy.size > MAX_BEES) MoreButton("Show ${busy.size - MAX_BEES} more", onOpenHive)
        if (resting.isNotEmpty()) {
            Row(
                modifier =
                    Modifier
                        .fillMaxWidth()
                        .padding(top = 6.dp)
                        .semantics(mergeDescendants = true) { contentDescription = count(resting.size, "bee resting", "bees resting") },
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(
                    text = if (busy.isEmpty()) "All resting" else "Resting",
                    style = MaterialTheme.typography.labelMedium,
                    color = LocalBiflokColors.current.faint,
                    modifier = Modifier.clearAndSetSemantics {},
                )
                resting.take(6).forEach { bee ->
                    BeeAvatar(
                        bee.name,
                        beePortrait(bee.id, bee.avatar),
                        bee.accent,
                        serverOrigin,
                        Modifier.clearAndSetSemantics {},
                        size = 28.dp,
                    )
                }
                if (resting.size > 6) {
                    Text(
                        text = "+${resting.size - 6}",
                        style = MaterialTheme.typography.labelMedium,
                        color = LocalBiflokColors.current.faint,
                        modifier = Modifier.clearAndSetSemantics {},
                    )
                }
            }
        }
    }
}

// ── Mail ────────────────────────────────────────────────────────────────────────────────────────

@Composable
internal fun BoardMailCard(
    section: TodaySection<MailBoard>,
    actions: BoardActions,
) {
    HiveCard(modifier = Modifier.testTag("card_mail")) {
        SectionTitle("Important mail", icon = Icons.Outlined.Mail, actionLabel = "Open mailbox", onAction = actions.onOpenMailbox)
        BoardSection(section, actions.onRetry, "mail_error") { mail ->
            val overview = mail.overview
            val broken = overview?.profiles.orEmpty().filter { it.status == "error" || !it.lastError.isNullOrBlank() }
            when {
                broken.isNotEmpty() ->
                    Note("${broken.joinToString { it.name }} can't be read right now.", MaterialTheme.colorScheme.error)
                overview != null && overview.profiles.isNotEmpty() ->
                    Note(
                        "${overview.totals.important} important of ${count(
                            overview.totals.handled,
                            "message",
                            "messages",
                        )} in the last 24 hours",
                    )
            }
            if (mail.items.isEmpty()) {
                if (overview != null && overview.profiles.isEmpty()) {
                    Note("Postmaster isn't watching a mailbox yet.")
                    MoreButton("Set one up", actions.onSetUpMail)
                } else {
                    Note("No important mail yet. Messages Postmaster marks as important show up here.")
                }
            }
            Column {
                mail.items.forEach { row ->
                    val sender = row.item.fromName?.takeIf { it.isNotBlank() } ?: row.item.fromAddr.orEmpty()
                    BoardRow(onClick = { actions.onOpenMail(row) }, tag = "board_mail_${row.item.id}") {
                        Box(
                            modifier =
                                Modifier
                                    .size(36.dp)
                                    .clip(CircleShape)
                                    .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.16f))
                                    .clearAndSetSemantics {},
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                senderInitials(sender),
                                style = MaterialTheme.typography.labelLarge,
                                color = MaterialTheme.colorScheme.primary,
                            )
                        }
                        BoardText(row.item.subject?.takeIf { it.isNotBlank() } ?: "(no subject)", sender)
                        BoardTime(row.item.receivedAt)
                    }
                }
            }
            val attention = overview?.attention?.size ?: 0
            if (attention > 0) {
                MoreButton("Review ${count(attention, "message that needs", "messages that need")} a look", actions.onReviewMail)
            }
        }
    }
}

// ── Calendar ────────────────────────────────────────────────────────────────────────────────────

@Composable
internal fun BoardCalendarCard(
    section: TodaySection<EventsPageDto>,
    actions: BoardActions,
    now: (EventsPageDto) -> LocalDateTime = ::boardNow,
) {
    var chosen by rememberSaveable { mutableStateOf<String?>(null) }
    val page = (section as? TodaySection.Ready)?.value
    val moment = page?.let(now)
    val today = moment?.toLocalDate()
    val days = today?.let { first -> List(OverviewBoardRepository.BOARD_DAYS.toInt()) { first.plusDays(it.toLong()) } }.orEmpty()
    val byDay = days.associateWith { remainingEvents(page?.events.orEmpty(), it, moment!!) }
    // The whole week until a day is picked; picking it again goes back to the week.
    val day = days.firstOrNull { it.toString() == chosen }
    HiveCard(modifier = Modifier.testTag("card_calendar")) {
        SectionTitle(
            title = "Calendar",
            icon = Icons.Outlined.CalendarMonth,
            actionLabel = "Open calendar",
            onAction = { actions.onOpenCalendar(day ?: today, null) },
        )
        BoardSection(section, actions.onRetry, "calendar_error") { ready ->
            if (today == null || moment == null) return@BoardSection
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                days.forEach { entry ->
                    DayCell(entry, entry == day, byDay[entry]?.size ?: 0) { chosen = if (entry == day) null else entry.toString() }
                }
            }
            val shown = weekAgenda(ready.events, day?.let(::listOf) ?: days, moment)
            shown.take(MAX_EVENTS).groupBy { it.day }.forEach { (date, entries) ->
                Text(
                    text =
                        when (date) {
                            today -> "Today"
                            today.plusDays(1) -> "Tomorrow"
                            else -> longDate(date)
                        },
                    style = MaterialTheme.typography.labelLarge,
                    color = LocalBiflokColors.current.muted,
                )
                Column {
                    entries.forEach { (_, event) ->
                        val calendar = ready.calendars.firstOrNull { it.url == event.calendar }
                        EventRow(event, date, calendar) { actions.onOpenCalendar(date, event) }
                    }
                }
            }
            if (shown.isEmpty()) {
                Note(
                    when (day) {
                        null -> "Nothing in the next 7 days."
                        today -> "Nothing more today."
                        else -> "Nothing planned."
                    },
                )
            }
            if (shown.size > MAX_EVENTS) {
                MoreButton("Show ${shown.size - MAX_EVENTS} more") { actions.onOpenCalendar(day ?: today, null) }
            }
        }
    }
}

@Composable
private fun RowScope.DayCell(
    day: LocalDate,
    selected: Boolean,
    events: Int,
    onClick: () -> Unit,
) {
    val c = LocalBiflokColors.current
    val ink = if (selected) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface
    Column(
        modifier =
            Modifier
                .weight(1f)
                .clip(MaterialTheme.shapes.medium)
                .background(if (selected) MaterialTheme.colorScheme.primary else c.raised)
                .selectable(selected = selected, role = Role.RadioButton, onClick = onClick)
                .heightIn(min = 60.dp)
                .padding(vertical = 7.dp)
                .testTag("board_day_$day")
                .clearAndSetSemantics {
                    contentDescription = "${longDate(day)}, ${if (events > 0) count(events, "event", "events") else "nothing planned"}"
                },
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(
            day.dayOfWeek.getDisplayName(TextStyle.SHORT, Locale.ENGLISH),
            style = MaterialTheme.typography.labelSmall,
            color = if (selected) ink else c.muted,
            maxLines = 1,
        )
        Text(day.dayOfMonth.toString(), style = MaterialTheme.typography.titleMedium, color = ink)
        val dot =
            when {
                events == 0 -> Color.Transparent
                selected -> ink
                else -> MaterialTheme.colorScheme.primary
            }
        Box(Modifier.size(5.dp).clip(CircleShape).background(dot))
    }
}

@Composable
private fun EventRow(
    event: CalendarEventDto,
    day: LocalDate,
    calendar: CalendarInfoDto?,
    onClick: () -> Unit,
) {
    val color = colorOf(calendar?.color)?.let { Color(it) }
    val start = spanOf(event)?.first
    val time = if (event.allDay || start == null || start.toLocalDate().isBefore(day)) "All day" else clockOf(start)
    BoardRow(onClick = onClick, tag = "board_event_${eventKey(event)}") {
        Text(time, style = MaterialTheme.typography.labelLarge, color = LocalBiflokColors.current.muted, modifier = Modifier.width(52.dp))
        Box(
            Modifier
                .width(4.dp)
                .fillMaxHeight()
                .heightIn(min = 28.dp)
                .clip(CircleShape)
                .background(color ?: MaterialTheme.colorScheme.primary),
        )
        BoardText(
            event.summary?.takeIf {
                it.isNotBlank()
            } ?: "Untitled event",
            listOfNotNull(calendar?.name, event.location).filter { it.isNotBlank() }.joinToString(),
        )
    }
}

// ── Research and teams ──────────────────────────────────────────────────────────────────────────

@Composable
internal fun BoardResearchCard(
    section: TodaySection<List<ResearchSummaryDto>>,
    actions: BoardActions,
) {
    HiveCard(modifier = Modifier.testTag("card_research")) {
        SectionTitle("Research", icon = Icons.Outlined.Science, actionLabel = "See all", onAction = actions.onOpenResearchList)
        BoardSection(section, actions.onRetry, "research_error") { reports ->
            if (reports.isEmpty()) {
                Note("Ask a question in Research and the report shows up here.")
                return@BoardSection
            }
            val running = reports.count(::isResearchLive)
            Note(if (running > 0) "$running in progress" else "Nothing in progress")
            Column {
                boardResearch(reports).forEach { report ->
                    BoardRow(onClick = { actions.onOpenResearch(report.id) }, tag = "board_research_${report.id}") {
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            BoardLines(report.question, researchStatusText(report.status), titleLines = 2)
                            if (isResearchLive(report)) Steps(researchStepIndex(report.status))
                        }
                        BoardTime(report.finishedAt ?: report.createdAt)
                    }
                }
            }
        }
    }
}

@Composable
private fun Steps(done: Int) {
    Row(
        modifier =
            Modifier.fillMaxWidth().clearAndSetSemantics {
                contentDescription = "Step ${minOf(done + 1, RESEARCH_STEPS)} of $RESEARCH_STEPS"
            },
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        repeat(RESEARCH_STEPS) { index ->
            val alpha =
                if (index < done) {
                    1f
                } else if (index == done) {
                    0.55f
                } else {
                    0.16f
                }
            Box(
                Modifier
                    .weight(1f)
                    .height(4.dp)
                    .clip(CircleShape)
                    .background(MaterialTheme.colorScheme.primary.copy(alpha = alpha)),
            )
        }
    }
}

@Composable
internal fun BoardTeamsCard(
    section: TodaySection<TeamsBoard>,
    serverOrigin: String?,
    actions: BoardActions,
) {
    HiveCard(modifier = Modifier.testTag("card_teams")) {
        SectionTitle("Teams", icon = Icons.Outlined.Groups, actionLabel = "See all", onAction = actions.onOpenTeams)
        BoardSection(section, actions.onRetry, "teams_error") { board ->
            if (board.runs.isEmpty()) {
                Note("Ask a team a question and its answer shows up here.")
                return@BoardSection
            }
            val working = board.runs.count { it.isLive }
            Note(if (working > 0) "$working at work" else "No team is at work")
            Column {
                board.runs.take(3).forEach { run ->
                    val members =
                        board.teams
                            .firstOrNull { it.id == run.teamId }
                            ?.members
                            .orEmpty()
                    BoardRow(onClick = { actions.onOpenTeamRun(run.id) }, tag = "board_team_run_${run.id}") {
                        if (members.isNotEmpty()) {
                            Row(Modifier.clearAndSetSemantics {}, horizontalArrangement = Arrangement.spacedBy((-8).dp)) {
                                members.take(3).forEach { BeeAvatar(it.displayName, it.avatar, null, serverOrigin, size = 28.dp) }
                            }
                        }
                        Column(Modifier.weight(1f)) { BoardLines(run.question, teamRunLine(run), titleLines = 2) }
                        BoardTime(run.finishedAt ?: run.createdAt)
                    }
                }
            }
        }
    }
}

// ── Pieces ──────────────────────────────────────────────────────────────────────────────────────

@Composable
private fun <T> BoardSection(
    section: TodaySection<T>,
    onRetry: () -> Unit,
    errorTag: String,
    content: @Composable (T) -> Unit,
) {
    when (section) {
        TodaySection.Loading -> CircularProgressIndicator(modifier = Modifier.size(24.dp))
        is TodaySection.Failed -> SectionFailure(message = section.message, onRetry = onRetry, testTag = errorTag)
        is TodaySection.Ready -> Column(verticalArrangement = Arrangement.spacedBy(8.dp)) { content(section.value) }
    }
}

@Composable
private fun BoardRow(
    onClick: () -> Unit,
    tag: String,
    content: @Composable RowScope.() -> Unit,
) {
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .clip(MaterialTheme.shapes.small)
                .clickable(role = Role.Button, onClick = onClick)
                .heightIn(min = 52.dp)
                .height(IntrinsicSize.Min)
                .padding(vertical = 7.dp)
                .testTag(tag),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        content = content,
    )
}

@Composable
private fun RowScope.BoardText(
    title: String,
    detail: String,
    detailColor: Color? = null,
) {
    Column(Modifier.weight(1f)) { BoardLines(title, detail, detailColor = detailColor) }
}

@Composable
private fun BoardLines(
    title: String,
    detail: String,
    titleLines: Int = 1,
    detailColor: Color? = null,
) {
    Text(title, style = MaterialTheme.typography.titleSmall, maxLines = titleLines, overflow = TextOverflow.Ellipsis)
    if (detail.isNotBlank()) {
        Text(
            detail,
            style = MaterialTheme.typography.bodySmall,
            color = detailColor ?: LocalBiflokColors.current.muted,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun BoardTime(timestamp: String?) {
    if (timestamp.isNullOrBlank()) return
    Text(relativeTime(timestamp), style = MaterialTheme.typography.labelMedium, color = LocalBiflokColors.current.faint, maxLines = 1)
}

@Composable
private fun Note(
    text: String,
    color: Color = LocalBiflokColors.current.muted,
) {
    Text(text, style = MaterialTheme.typography.bodyMedium, color = color)
}

@Composable
private fun MoreButton(
    label: String,
    onClick: () -> Unit,
) {
    TextButton(onClick = onClick, modifier = Modifier.heightIn(min = 48.dp)) { Text(label) }
}
