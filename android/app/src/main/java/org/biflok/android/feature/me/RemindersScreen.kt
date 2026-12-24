package org.biflok.android.feature.me

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AddAlarm
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme
import java.time.Instant

private enum class ScheduleConfirmAction {
    Pause,
    Resume,
    Delete,
}

private data class PendingScheduleConfirm(
    val schedule: MeScheduleDto,
    val action: ScheduleConfirmAction,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun RemindersScreen(
    state: RemindersUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onAcknowledge: (Long) -> Unit,
    onSnooze: (Long, Int) -> Unit,
    onPauseSchedule: (Long) -> Unit,
    onResumeSchedule: (Long) -> Unit,
    modifier: Modifier = Modifier,
    now: Instant = Instant.now(),
    onNewReminder: (() -> Unit)? = null,
    onDeleteSchedule: (Long) -> Unit = {},
) {
    var pendingConfirm by remember { mutableStateOf<PendingScheduleConfirm?>(null) }

    pendingConfirm?.takeIf { it.action == ScheduleConfirmAction.Delete }?.let { pending ->
        val name = pending.schedule.title.ifBlank { pending.schedule.message }
        ConfirmDialog(
            title = "Delete this reminder?",
            message = "\"$name\" will be removed and will not fire again. This can't be undone.",
            confirmLabel = "Delete",
            tone = ConfirmTone.Destructive,
            onConfirm = {
                pendingConfirm = null
                onDeleteSchedule(pending.schedule.id)
            },
            onDismiss = { pendingConfirm = null },
        )
    }

    pendingConfirm?.takeIf { it.action != ScheduleConfirmAction.Delete }?.let { pending ->
        val isPause = pending.action == ScheduleConfirmAction.Pause
        val name = pending.schedule.title.ifBlank { pending.schedule.message }
        ConfirmDialog(
            title = if (isPause) "Pause this reminder?" else "Resume this reminder?",
            message =
                if (isPause) {
                    "Biflok will stop sending \"$name\" until you resume it."
                } else {
                    "Biflok will start sending \"$name\" again on its schedule."
                },
            confirmLabel = if (isPause) "Pause it" else "Resume it",
            tone = ConfirmTone.Outward,
            onConfirm = {
                pendingConfirm = null
                if (isPause) onPauseSchedule(pending.schedule.id) else onResumeSchedule(pending.schedule.id)
            },
            onDismiss = { pendingConfirm = null },
        )
    }

    val hasData =
        state.upcoming.isNotEmpty() ||
            state.delivered.isNotEmpty() ||
            state.schedules.isNotEmpty()
    when {
        state.loading && !hasData -> {
            LoadingList(
                modifier = modifier.testTag("reminders_loading"),
                rows = 4,
            )
            return
        }
        state.error != null && !hasData -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.testTag("reminders_error"),
            )
            return
        }
    }

    val jobsBusy = state.busyJobId != null || state.busyScheduleId != null
    Box(modifier = modifier.fillMaxSize()) {
        PullToRefreshBox(
            isRefreshing = state.refreshing,
            onRefresh = onRefresh,
            modifier = Modifier.fillMaxSize().testTag("reminders_screen"),
        ) {
            LazyColumn(
                modifier = Modifier.fillMaxSize().testTag("reminders_list"),
                contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 16.dp, bottom = 96.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                item(key = "header") {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(
                            text = "Reminders",
                            style = MaterialTheme.typography.headlineMedium,
                        )
                        if (state.error != null) {
                            Row(
                                modifier = Modifier.fillMaxWidth().testTag("reminders_inline_error"),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Text(
                                    text = state.error,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.error,
                                    modifier = Modifier.weight(1f),
                                )
                                TextButton(onClick = onRetry) { Text("Retry") }
                            }
                        }
                        if (state.notice != null) {
                            Text(
                                text = state.notice,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.primary,
                                modifier = Modifier.testTag("reminders_notice"),
                            )
                        }
                        if (state.actionError != null) {
                            Text(
                                text = state.actionError,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.error,
                                modifier = Modifier.testTag("reminders_action_error"),
                            )
                        }
                    }
                }

                if (!hasData) {
                    item(key = "empty") {
                        EmptyState(
                            title = "No reminders yet",
                            message = "Reminders, timers and schedules from Biflok will show up here.",
                            actionLabel = "Refresh",
                            onAction = onRefresh,
                            modifier = Modifier.testTag("reminders_empty"),
                        )
                    }
                } else {
                    item(key = "upcoming_header") {
                        SectionHeader(title = "Upcoming", count = state.upcoming.size)
                    }
                    if (state.upcoming.isEmpty()) {
                        item(key = "upcoming_empty") {
                            Text(
                                text = "No upcoming reminders.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.testTag("reminders_upcoming_empty"),
                            )
                        }
                    } else {
                        items(state.upcoming, key = { "upcoming_${it.id}" }) { job ->
                            JobCard(
                                job = job,
                                upcoming = true,
                                busy = jobsBusy,
                                onAcknowledge = { onAcknowledge(job.id) },
                                onSnooze = { onSnooze(job.id, SnoozeRequest.DEFAULT_SNOOZE_MINUTES) },
                                now = now,
                            )
                        }
                    }

                    item(key = "delivered_header") {
                        SectionHeader(title = "Delivered", count = state.delivered.size)
                    }
                    if (state.delivered.isEmpty()) {
                        item(key = "delivered_empty") {
                            Text(
                                text = "No delivered reminders yet.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.testTag("reminders_delivered_empty"),
                            )
                        }
                    } else {
                        items(state.delivered, key = { "delivered_${it.id}" }) { job ->
                            DeliveredJobRow(
                                job = job,
                                busy = jobsBusy,
                                onAcknowledge = { onAcknowledge(job.id) },
                                onSnooze = { onSnooze(job.id, SnoozeRequest.DEFAULT_SNOOZE_MINUTES) },
                                now = now,
                            )
                        }
                    }

                    item(key = "schedules_header") {
                        SectionHeader(title = "Schedules", count = state.schedules.size)
                    }
                    if (state.schedules.isEmpty()) {
                        item(key = "schedules_empty") {
                            Text(
                                text = "No reminders or repeating schedules.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.testTag("reminders_schedules_empty"),
                            )
                        }
                    } else {
                        items(state.schedules, key = { "schedule_${it.id}" }) { schedule ->
                            ScheduleCard(
                                schedule = schedule,
                                busy = state.busyScheduleId == schedule.id || state.busyJobId != null,
                                onPause = { pendingConfirm = PendingScheduleConfirm(schedule, ScheduleConfirmAction.Pause) },
                                onResume = { pendingConfirm = PendingScheduleConfirm(schedule, ScheduleConfirmAction.Resume) },
                                onDelete = { pendingConfirm = PendingScheduleConfirm(schedule, ScheduleConfirmAction.Delete) },
                                now = now,
                            )
                        }
                    }
                }
            }
        }
        if (onNewReminder != null) {
            ExtendedFloatingActionButton(
                onClick = onNewReminder,
                icon = { Icon(Icons.Outlined.AddAlarm, contentDescription = null) },
                text = { Text("New reminder") },
                containerColor = MaterialTheme.colorScheme.primary,
                contentColor = MaterialTheme.colorScheme.onPrimary,
                modifier = Modifier.align(Alignment.BottomEnd).padding(16.dp).testTag("reminders_new"),
            )
        }
    }
}

@Composable
private fun SectionHeader(
    title: String,
    count: Int,
) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Text(
            text = title,
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
        )
        Text(
            text = count.toString(),
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DeliveredJobRow(
    job: MeJobDto,
    busy: Boolean,
    onAcknowledge: () -> Unit,
    onSnooze: () -> Unit,
    now: Instant,
) {
    if (!isAcknowledgeable(job)) {
        JobCard(
            job = job,
            upcoming = false,
            busy = busy,
            onAcknowledge = onAcknowledge,
            onSnooze = onSnooze,
            now = now,
        )
        return
    }
    val scope = rememberCoroutineScope()
    val dismissState = rememberSwipeToDismissBoxState()
    SwipeToDismissBox(
        state = dismissState,
        backgroundContent = {
            Box(
                modifier =
                    Modifier
                        .fillMaxSize()
                        .background(MaterialTheme.colorScheme.primaryContainer)
                        .padding(horizontal = 16.dp),
                contentAlignment = Alignment.CenterEnd,
            ) {
                Text(
                    text = "Acknowledge",
                    color = MaterialTheme.colorScheme.onPrimaryContainer,
                    style = MaterialTheme.typography.labelLarge,
                )
            }
        },
        enableDismissFromStartToEnd = false,
        enableDismissFromEndToStart = !busy,
        onDismiss = { value ->
            if (value == SwipeToDismissBoxValue.EndToStart && !busy) {
                onAcknowledge()
            }
            scope.launch { dismissState.reset() }
        },
        modifier = Modifier.testTag("job_swipe_${job.id}"),
    ) {
        JobCard(
            job = job,
            upcoming = false,
            busy = busy,
            onAcknowledge = onAcknowledge,
            onSnooze = onSnooze,
            now = now,
        )
    }
}

@Composable
private fun JobCard(
    job: MeJobDto,
    upcoming: Boolean,
    busy: Boolean,
    onAcknowledge: () -> Unit,
    onSnooze: () -> Unit,
    now: Instant,
) {
    val acknowledged = job.acknowledgedAt != null
    val statusLabel = if (acknowledged) "Acknowledged" else jobStatusLabel(job.status)
    val statusTone =
        when {
            acknowledged -> StatePillTone.Info
            job.status.equals("delivered", ignoreCase = true) -> StatePillTone.Working
            job.status.equals("leased", ignoreCase = true) -> StatePillTone.Waiting
            job.status.equals("cancelled", ignoreCase = true) -> StatePillTone.Neutral
            else -> StatePillTone.Info
        }
    Card(
        modifier = Modifier.fillMaxWidth().testTag("job_card_${job.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.Top,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = job.message.ifBlank { "(no message)" },
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                StatePill(
                    label = statusLabel,
                    tone = statusTone,
                    modifier = Modifier.testTag("job_status_${job.id}"),
                )
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                StatePill(
                    label = jobKindLabel(job.kind),
                    tone = StatePillTone.Neutral,
                    modifier = Modifier.testTag("job_kind_${job.id}"),
                )
                if (!upcoming) {
                    Text(
                        text = notificationLabel(job),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("job_notify_${job.id}"),
                    )
                }
            }
            if (!job.dueAt.isNullOrBlank()) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(
                        text = "Due",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    RelativeTime(timestamp = job.dueAt, now = now)
                }
            }
            if (!upcoming && job.deliveredAt != null) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(
                        text = "Delivered",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    RelativeTime(timestamp = job.deliveredAt, now = now)
                }
            }
            if (job.acknowledgedAt != null) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(
                        text = "Acknowledged",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    RelativeTime(timestamp = job.acknowledgedAt, now = now)
                }
            }
            if (!job.snoozedDueAt.isNullOrBlank()) {
                if (job.snoozedStatus.equals("cancelled", ignoreCase = true)) {
                    Text(
                        text = "Snooze cancelled",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        Text(
                            text = "Snoozed until",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        RelativeTime(timestamp = job.snoozedDueAt, now = now)
                    }
                }
            }
            if (!upcoming && (isAcknowledgeable(job) || canSnooze(job))) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (isAcknowledgeable(job)) {
                        TextButton(
                            onClick = onAcknowledge,
                            enabled = !busy,
                            modifier = Modifier.heightIn(min = 48.dp).testTag("job_acknowledge_${job.id}"),
                        ) {
                            Text("Acknowledge")
                        }
                    }
                    if (canSnooze(job)) {
                        TextButton(
                            onClick = onSnooze,
                            enabled = !busy,
                            modifier = Modifier.heightIn(min = 48.dp).testTag("job_snooze_${job.id}"),
                        ) {
                            Text("Snooze ${SnoozeRequest.DEFAULT_SNOOZE_MINUTES} min")
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ScheduleCard(
    schedule: MeScheduleDto,
    busy: Boolean,
    onPause: () -> Unit,
    onResume: () -> Unit,
    now: Instant,
    onDelete: () -> Unit = {},
) {
    val title = schedule.title.ifBlank { schedule.message }.ifBlank { "Reminder" }
    val stateLabel = scheduleStateLabel(schedule, now)
    val stateTone =
        when {
            schedule.calendarManaged -> StatePillTone.Info
            scheduleIsPaused(schedule, now) -> StatePillTone.Waiting
            !schedule.enabled -> StatePillTone.Neutral
            else -> StatePillTone.Working
        }
    val canPause = scheduleCanPause(schedule, now)
    val canResume = scheduleCanResume(schedule, now)
    Card(
        modifier = Modifier.fillMaxWidth().testTag("schedule_card_${schedule.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.Top,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    Text(
                        text = title,
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    if (schedule.message.isNotBlank() && schedule.message != title) {
                        Text(
                            text = schedule.message,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                StatePill(
                    label = stateLabel,
                    tone = stateTone,
                    modifier = Modifier.testTag("schedule_state_${schedule.id}"),
                )
            }
            Text(
                text = "Repeats: ${scheduleRepeatLabel(schedule)}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            val meta =
                buildList {
                    add("Via ${scheduleChannelLabel(schedule)}")
                    if (!schedule.areaId.isNullOrBlank()) add("Area ${schedule.areaId}")
                }.joinToString(" · ")
            Text(
                text = meta,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (schedule.calendarManaged) {
                Text(
                    text = "Managed by its connected calendar.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            } else if (!schedule.nextRunAt.isNullOrBlank() && (schedule.enabled || scheduleIsPaused(schedule, now))) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(
                        text = "Next",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    RelativeTime(timestamp = schedule.nextRunAt, now = now)
                }
            }
            val canDelete = !schedule.calendarManaged
            if (canPause || canResume || canDelete) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (canResume) {
                        TextButton(
                            onClick = onResume,
                            enabled = !busy,
                            modifier = Modifier.heightIn(min = 48.dp).testTag("schedule_resume_${schedule.id}"),
                        ) {
                            Text("Resume")
                        }
                    } else if (canPause) {
                        TextButton(
                            onClick = onPause,
                            enabled = !busy,
                            modifier = Modifier.heightIn(min = 48.dp).testTag("schedule_pause_${schedule.id}"),
                        ) {
                            Text("Pause")
                        }
                    }
                    Spacer(Modifier.weight(1f))
                    if (canDelete) {
                        TextButton(
                            onClick = onDelete,
                            enabled = !busy,
                            colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                            modifier = Modifier.heightIn(min = 48.dp).testTag("schedule_delete_${schedule.id}"),
                        ) {
                            Text("Delete")
                        }
                    }
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun RemindersScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        RemindersScreen(
            state =
                RemindersUiState(
                    loading = false,
                    upcoming =
                        listOf(
                            MeJobDto(
                                id = 50,
                                kind = "reminder",
                                message = "Call the dentist before noon.",
                                status = "queued",
                                dueAt = "2026-12-16T18:30:00Z",
                            ),
                        ),
                    delivered =
                        listOf(
                            MeJobDto(
                                id = 41,
                                kind = "reminder",
                                message = "Take out the bins.",
                                status = "delivered",
                                dueAt = "2026-12-16T07:00:00Z",
                                deliveredAt = "2026-12-16T07:00:05Z",
                                notifyStatus = "sent",
                                notifyKind = "ha_notify",
                            ),
                        ),
                    schedules =
                        listOf(
                            MeScheduleDto(
                                id = 7,
                                title = "Bin day",
                                message = "Take out the bins.",
                                repeats = "every Tuesday at 07:00",
                                nextRunAt = "2026-12-22T07:00:00+01:00",
                                enabled = true,
                            ),
                        ),
                ),
            onRefresh = {},
            onRetry = {},
            onAcknowledge = {},
            onSnooze = { _, _ -> },
            onPauseSchedule = {},
            onResumeSchedule = {},
        )
    }
}
