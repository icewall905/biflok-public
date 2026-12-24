package org.biflok.android.feature.today

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.Chat
import androidx.compose.material.icons.outlined.AddAlarm
import androidx.compose.material.icons.outlined.Alarm
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material.icons.outlined.Bolt
import androidx.compose.material.icons.outlined.Computer
import androidx.compose.material.icons.outlined.Event
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.Groups
import androidx.compose.material.icons.outlined.Hive
import androidx.compose.material.icons.outlined.Inventory2
import androidx.compose.material.icons.outlined.NotificationsActive
import androidx.compose.material.icons.outlined.Psychology
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material.icons.outlined.Thermostat
import androidx.compose.material.icons.outlined.Warning
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.Eyebrow
import org.biflok.android.core.ui.HexIcon
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.SectionTitle
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import java.util.Locale

/** The shortcuts on Today: each opens the place where that thing is done on the phone. */
enum class TodayQuickAction(
    val label: String,
    val icon: ImageVector,
) {
    Ask("Ask", Icons.AutoMirrored.Outlined.Chat),
    Remind("Remind me", Icons.Outlined.AddAlarm),
    Remember("Remember", Icons.Outlined.Psychology),
    Research("Research", Icons.Outlined.Science),
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TodayScreen(
    state: TodayUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onOpenDeepLink: (String) -> Unit,
    modifier: Modifier = Modifier,
    onQuickAction: (TodayQuickAction) -> Unit = {},
    onOpenHive: () -> Unit = {},
    onOpenReminders: () -> Unit = {},
    onOpenDesktop: () -> Unit = {},
    board: OverviewBoardState? = null,
    boardActions: BoardActions = BoardActions(),
    serverOrigin: String? = null,
) {
    if (state.loading) {
        Column(
            modifier = modifier.fillMaxSize().testTag("today_skeleton"),
        ) {
            LoadingList(rows = 4)
        }
        return
    }
    if (state.fatalError != null) {
        ErrorState(
            message = state.fatalError,
            onRetry = onRetry,
            modifier = modifier.fillMaxSize().testTag("today_error"),
        )
        return
    }
    PullToRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = onRefresh,
        modifier = modifier.fillMaxSize().testTag("today_screen"),
    ) {
        LazyColumn(
            modifier = Modifier.fillMaxSize().testTag("today_list"),
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 4.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            item(key = "greeting") {
                TodayGreeting(
                    greetingName = state.greetingName,
                    partOfDay = state.partOfDay,
                    assistantName = state.assistantName,
                    overview = (state.overview as? TodaySection.Ready)?.value,
                )
            }
            item(key = "quick_actions") {
                QuickActions(onQuickAction = onQuickAction)
            }
            item(key = "hive") {
                HiveCard(section = state.hive, onRetry = onRetry, onOpen = onOpenHive) {
                    (board?.bees as? TodaySection.Ready)?.value?.takeIf { it.isNotEmpty() }?.let { bees ->
                        BoardBees(bees, serverOrigin, boardActions.onOpenBee, onOpenHive)
                    }
                }
            }
            board?.mail?.let { item(key = "mail") { BoardMailCard(it, boardActions) } }
            board?.calendar?.let { item(key = "calendar") { BoardCalendarCard(it, boardActions) } }
            board?.research?.let { item(key = "research") { BoardResearchCard(it, boardActions) } }
            board?.teams?.let { item(key = "teams") { BoardTeamsCard(it, serverOrigin, boardActions) } }
            item(key = "reminders") {
                RemindersCard(
                    section = state.reminders,
                    onRetry = onRetry,
                    onOpen = onOpenReminders,
                    onAdd = { onQuickAction(TodayQuickAction.Remind) },
                )
            }
            item(key = "desktop") {
                DesktopCard(section = state.desktop, onRetry = onRetry, onOpen = onOpenDesktop)
            }
            item(key = "feed_header") {
                SectionTitle(
                    title = "Feed",
                    icon = Icons.Outlined.NotificationsActive,
                    modifier = Modifier.padding(top = 6.dp),
                )
            }
            when (val feed = state.feed) {
                TodaySection.Loading -> {
                    item(key = "feed_loading") { LoadingList(rows = 2) }
                }
                is TodaySection.Failed -> {
                    item(key = "feed_error") {
                        HiveCard {
                            SectionFailure(message = feed.message, onRetry = onRetry, testTag = "feed_error_card")
                        }
                    }
                }
                is TodaySection.Ready -> {
                    if (feed.value.isEmpty()) {
                        item(key = "feed_empty") {
                            HiveCard {
                                EmptyState(
                                    title = "Nothing new",
                                    message = "New research, replies, runs and reminders will show up here.",
                                    modifier = Modifier.testTag("feed_empty"),
                                )
                            }
                        }
                    } else {
                        items(feed.value, key = { it.id }) { item ->
                            FeedItemRow(
                                item = item,
                                onOpenDeepLink = onOpenDeepLink,
                                isLast = item == feed.value.last(),
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun TodayGreeting(
    greetingName: String,
    partOfDay: String,
    assistantName: String?,
    overview: MeOverviewDto?,
) {
    val c = LocalBiflokColors.current
    val greeting =
        when (partOfDay.lowercase()) {
            "morning" -> "Good morning"
            "afternoon" -> "Good afternoon"
            "evening" -> "Good evening"
            "night" -> "Good night"
            else -> "Today"
        }
    val date =
        remember {
            LocalDate.now().format(DateTimeFormatter.ofPattern("EEEE d MMMM", Locale.getDefault()))
        }
    Column(
        modifier = Modifier.fillMaxWidth().padding(top = 8.dp, bottom = 2.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Eyebrow(date)
        Text(
            text = if (greetingName.isBlank()) greeting else "$greeting, $greetingName",
            style = MaterialTheme.typography.headlineMedium,
        )
        if (!assistantName.isNullOrBlank()) {
            val trimmedAssistant = assistantName.trim()
            val header =
                if (trimmedAssistant.equals("Biflok", ignoreCase = true)) {
                    "Biflok"
                } else {
                    "Biflok · $trimmedAssistant"
                }
            Text(
                text = header,
                style = MaterialTheme.typography.bodyMedium,
                color = c.muted,
            )
        }
        val chips =
            buildList {
                overview?.weather?.let { w ->
                    val temp = w.tempC?.let { "${it.toInt()}°" }
                    val text = listOfNotNull(temp, w.summary.takeIf { it.isNotBlank() }).joinToString(" ")
                    if (text.isNotBlank()) add(Icons.Outlined.Thermostat to text)
                }
                overview?.today?.nextEvent?.takeIf { it.summary.isNotBlank() }?.let { e ->
                    add(Icons.Outlined.Event to e.summary)
                }
                overview?.today?.packagesOnWay?.takeIf { it > 0 }?.let { n ->
                    add(Icons.Outlined.Inventory2 to if (n == 1) "1 parcel on its way" else "$n parcels on their way")
                }
            }
        if (chips.isNotEmpty()) {
            Row(
                modifier = Modifier.padding(top = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                chips.take(2).forEach { (icon, text) -> InfoChip(icon = icon, text = text) }
            }
        }
    }
}

@Composable
private fun InfoChip(
    icon: ImageVector,
    text: String,
) {
    val c = LocalBiflokColors.current
    Row(
        modifier =
            Modifier
                .clip(CircleShape)
                .background(MaterialTheme.colorScheme.surface)
                .border(1.dp, c.line, CircleShape)
                .padding(horizontal = 10.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(icon, contentDescription = null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(16.dp))
        Text(
            text = text,
            style = MaterialTheme.typography.labelMedium,
            color = c.muted,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun QuickActions(onQuickAction: (TodayQuickAction) -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth().testTag("today_quick_actions"),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        TodayQuickAction.entries.forEachIndexed { index, action ->
            Column(
                modifier =
                    Modifier
                        .weight(1f)
                        .clip(MaterialTheme.shapes.medium)
                        .clickable(role = Role.Button) { onQuickAction(action) }
                        .padding(vertical = 6.dp)
                        .testTag("quick_${action.name.lowercase()}"),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                HexIcon(icon = action.icon, size = 54.dp, filled = index == 0)
                Text(
                    text = action.label,
                    style = MaterialTheme.typography.labelMedium,
                    maxLines = 1,
                )
            }
        }
    }
}

@Composable
private fun DesktopCard(
    section: TodaySection<List<DesktopSessionDto>>,
    onRetry: () -> Unit,
    onOpen: () -> Unit,
) {
    val live = (section as? TodaySection.Ready)?.value?.isNotEmpty() == true
    HiveCard(modifier = Modifier.testTag("card_desktop"), onClick = onOpen, highlight = live) {
        SectionTitle(title = "Desktop", icon = Icons.Outlined.Computer)
        when (section) {
            TodaySection.Loading -> CircularProgressIndicator(modifier = Modifier.size(24.dp))
            is TodaySection.Failed ->
                SectionFailure(
                    message = section.message,
                    onRetry = onRetry,
                    testTag = "desktop_error",
                )
            is TodaySection.Ready -> {
                if (section.value.isEmpty()) {
                    Text(
                        text = "Desktop Bee isn't running on any PC.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    section.value.forEach { session ->
                        DesktopSessionRow(session)
                    }
                }
            }
        }
    }
}

@Composable
private fun DesktopSessionRow(session: DesktopSessionDto) {
    val modeTone =
        when (session.mode.lowercase()) {
            "driving" -> StatePillTone.Working
            "asking" -> StatePillTone.Waiting
            "watching" -> StatePillTone.Info
            else -> StatePillTone.Idle
        }
    Column(
        modifier = Modifier.fillMaxWidth().testTag("desktop_session_${session.id}"),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = session.personName.ifBlank { session.person.ifBlank { "Desktop" } },
                style = MaterialTheme.typography.bodyLarge,
                modifier = Modifier.weight(1f),
            )
            if (session.busy) {
                StatePill(label = "Busy", tone = StatePillTone.Working)
            }
            StatePill(label = session.mode.replaceFirstChar { it.uppercase() }, tone = modeTone)
        }
        val detail =
            buildList {
                if (session.platform.isNotBlank()) add(session.platform)
                add(
                    when {
                        session.controllable -> "Phone control: allowed"
                        !session.remoteAllowed -> "Phone control: off on PC"
                        else -> "Monitoring only"
                    },
                )
            }.joinToString(" · ")
        Text(
            text = detail,
            style = MaterialTheme.typography.bodySmall,
            color = LocalBiflokColors.current.faint,
        )
    }
}

@Composable
private fun RemindersCard(
    section: TodaySection<List<UpcomingReminder>>,
    onRetry: () -> Unit,
    onOpen: () -> Unit,
    onAdd: () -> Unit,
) {
    HiveCard(modifier = Modifier.testTag("card_reminders")) {
        SectionTitle(
            title = "Upcoming reminders",
            icon = Icons.Outlined.Alarm,
            actionLabel = "See all",
            onAction = onOpen,
        )
        when (section) {
            TodaySection.Loading -> CircularProgressIndicator(modifier = Modifier.size(24.dp))
            is TodaySection.Failed ->
                SectionFailure(
                    message = section.message,
                    onRetry = onRetry,
                    testTag = "reminders_error",
                )
            is TodaySection.Ready -> {
                if (section.value.isEmpty()) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(
                            text = "No reminders coming up.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.weight(1f),
                        )
                        TextButton(onClick = onAdd) { Text("Add one") }
                    }
                } else {
                    section.value.forEach { reminder ->
                        Row(
                            modifier =
                                Modifier
                                    .fillMaxWidth()
                                    .heightIn(min = 44.dp)
                                    .testTag("reminder_${reminder.id}"),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            Box(
                                modifier =
                                    Modifier
                                        .size(8.dp)
                                        .clip(CircleShape)
                                        .background(MaterialTheme.colorScheme.primary),
                            )
                            Text(
                                text = reminder.message,
                                style = MaterialTheme.typography.bodyMedium,
                                modifier = Modifier.weight(1f),
                            )
                            if (reminder.dueAt.isNotBlank()) {
                                RelativeTime(timestamp = reminder.dueAt)
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun HiveCard(
    section: TodaySection<HiveSummary>,
    onRetry: () -> Unit,
    onOpen: () -> Unit,
    bees: @Composable () -> Unit = {},
) {
    val c = LocalBiflokColors.current
    HiveCard(modifier = Modifier.testTag("card_hive"), onClick = onOpen) {
        SectionTitle(
            title = "Hive",
            icon = Icons.Outlined.Hive,
            trailing = {
                val hive = (section as? TodaySection.Ready)?.value
                if (hive?.paused == true) {
                    StatePill(label = "Paused", tone = StatePillTone.Waiting)
                } else if (hive != null && hive.failed > 0) {
                    StatePill(label = "${hive.failed} failed", tone = StatePillTone.Failed)
                } else if (hive != null) {
                    StatePill(label = "Humming", tone = StatePillTone.Working)
                }
            },
        )
        when (section) {
            TodaySection.Loading -> CircularProgressIndicator(modifier = Modifier.size(24.dp))
            is TodaySection.Failed ->
                SectionFailure(
                    message = section.message,
                    onRetry = onRetry,
                    testTag = "hive_error",
                )
            is TodaySection.Ready -> {
                val hive = section.value
                val summary = "${hive.totalBees} bees · ${hive.busy} busy · ${hive.failed} need attention"
                Row(
                    modifier =
                        Modifier
                            .fillMaxWidth()
                            .testTag("hive_summary")
                            .semantics(mergeDescendants = true) { contentDescription = summary },
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    StatTile("Bees", hive.totalBees, MaterialTheme.colorScheme.primary, Modifier.weight(1f))
                    StatTile("Busy", hive.busy, c.info, Modifier.weight(1f))
                    StatTile("Runs today", hive.runsToday, c.ok, Modifier.weight(1f))
                    StatTile("Attention", hive.failed, if (hive.failed > 0) c.bad else c.faint, Modifier.weight(1f))
                }
            }
        }
        bees()
    }
}

@Composable
private fun StatTile(
    label: String,
    value: Int,
    color: Color,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier =
            modifier
                .clip(MaterialTheme.shapes.small)
                .background(color.copy(alpha = 0.10f))
                .padding(horizontal = 10.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(0.dp),
    ) {
        Text(text = value.toString(), style = MaterialTheme.typography.headlineSmall, color = color)
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = LocalBiflokColors.current.muted,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

private data class FeedKind(
    val label: String,
    val tone: StatePillTone,
    val icon: ImageVector,
)

private fun feedKind(kind: String): FeedKind =
    when (kind.lowercase()) {
        "research_done" -> FeedKind("Research done", StatePillTone.Neutral, Icons.Outlined.Science)
        "research_failed" -> FeedKind("Research failed", StatePillTone.Failed, Icons.Outlined.Science)
        "board_reply" -> FeedKind("Board reply", StatePillTone.Info, Icons.Outlined.Forum)
        "team_run_done" -> FeedKind("Team run", StatePillTone.Neutral, Icons.Outlined.Groups)
        "automation_failed" -> FeedKind("Automation failed", StatePillTone.Failed, Icons.Outlined.Bolt)
        "reminder" -> FeedKind("Reminder", StatePillTone.Waiting, Icons.Outlined.Alarm)
        "digest" -> FeedKind("Digest", StatePillTone.Neutral, Icons.Outlined.AutoAwesome)
        else ->
            FeedKind(
                kind.replace('_', ' ').replaceFirstChar { it.uppercase() },
                StatePillTone.Neutral,
                if (kind.contains("fail")) Icons.Outlined.Warning else Icons.Outlined.AutoAwesome,
            )
    }

@Composable
private fun FeedItemRow(
    item: FeedItem,
    onOpenDeepLink: (String) -> Unit,
    isLast: Boolean,
) {
    val c = LocalBiflokColors.current
    val kind = feedKind(item.kind)
    val tint =
        when (kind.tone) {
            StatePillTone.Failed -> c.bad
            StatePillTone.Info -> c.info
            StatePillTone.Waiting -> c.warn
            else -> MaterialTheme.colorScheme.primary
        }
    Row(
        modifier = Modifier.fillMaxWidth().height(androidx.compose.foundation.layout.IntrinsicSize.Min),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            modifier = Modifier.fillMaxHeight(),
        ) {
            HexIcon(icon = kind.icon, size = 38.dp, tint = tint)
            if (!isLast) {
                Box(
                    modifier =
                        Modifier
                            .padding(top = 4.dp)
                            .width(1.5.dp)
                            .weight(1f)
                            .background(c.line),
                )
            }
        }
        HiveCard(
            modifier =
                Modifier
                    .weight(1f)
                    .heightIn(min = 48.dp)
                    .testTag("feed_item_${item.id}"),
            onClick = { onOpenDeepLink(FeedDeepLinks.uriFor(item)) },
            contentPadding = 14.dp,
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                StatePill(label = kind.label, tone = kind.tone)
                Spacer(Modifier.weight(1f))
                if (item.at.isNotBlank()) {
                    RelativeTime(timestamp = item.at)
                }
            }
            Text(
                text = item.title.ifBlank { "Biflok" },
                style = MaterialTheme.typography.titleSmall,
            )
            if (item.body.isNotBlank()) {
                Text(
                    text = item.body,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Composable
internal fun SectionFailure(
    message: String,
    onRetry: () -> Unit,
    testTag: String,
) {
    Row(
        modifier = Modifier.fillMaxWidth().testTag(testTag),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = message,
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.error,
            modifier = Modifier.weight(1f),
        )
        TextButton(onClick = onRetry, modifier = Modifier.heightIn(min = 48.dp)) {
            Text("Retry")
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun TodayScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        TodayScreen(
            state =
                TodayUiState(
                    loading = false,
                    greetingName = "Hugo",
                    partOfDay = "evening",
                    assistantName = "Biflok",
                    desktop =
                        TodaySection.Ready(
                            listOf(
                                DesktopSessionDto(
                                    id = "session-1",
                                    personName = "Hugo",
                                    platform = "kde-wayland",
                                    mode = "idle",
                                    remoteAllowed = true,
                                    controllable = true,
                                ),
                            ),
                        ),
                    reminders =
                        TodaySection.Ready(
                            listOf(
                                UpcomingReminder(id = 42, message = "Call the dentist", dueAt = "2026-12-16T18:30:00Z"),
                            ),
                        ),
                    hive = TodaySection.Ready(HiveSummary(totalBees = 4, busy = 1, failed = 1, paused = false, runsToday = 9)),
                    feed =
                        TodaySection.Ready(
                            listOf(
                                FeedItem(
                                    id = "research:42",
                                    kind = "research_done",
                                    title = "Research finished: heat pumps",
                                    body = "The report is ready to read.",
                                    at = "2026-12-16T14:29:00Z",
                                    link = "biflok://research/42",
                                ),
                            ),
                        ),
                ),
            onRefresh = {},
            onRetry = {},
            onOpenDeepLink = {},
            onQuickAction = {},
        )
    }
}
