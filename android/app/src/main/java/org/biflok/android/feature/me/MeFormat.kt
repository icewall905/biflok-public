package org.biflok.android.feature.me

import org.biflok.android.core.ui.parseServerInstant
import java.time.Instant

/** View helpers mirroring the console copy in web/src/pages/planner and web/src/person. */
data class ReminderJobLists(
    val upcoming: List<MeJobDto>,
    val delivered: List<MeJobDto>,
)

fun splitReminderJobs(
    jobs: List<MeJobDto>,
    history: List<MeJobDto> = emptyList(),
): ReminderJobLists {
    val upcoming =
        jobs
            .filter { it.status.equals("queued", ignoreCase = true) || it.status.equals("leased", ignoreCase = true) }
            .sortedWith(
                compareBy<MeJobDto> { parseServerInstant(it.dueAt.orEmpty())?.toEpochMilli() ?: Long.MAX_VALUE }
                    .thenBy { it.id },
            )
    val source = history.ifEmpty { jobs }
    val delivered =
        source
            .filter {
                it.status.equals("delivered", ignoreCase = true) || it.status.equals("cancelled", ignoreCase = true)
            }.distinctBy { it.id }
            .sortedWith(
                compareByDescending<MeJobDto> {
                    parseServerInstant(it.deliveredAt ?: it.dueAt.orEmpty())?.toEpochMilli() ?: Long.MIN_VALUE
                }.thenByDescending { it.id },
            )
    return ReminderJobLists(upcoming = upcoming, delivered = delivered)
}

fun jobKindLabel(raw: String): String =
    raw
        .replace('_', ' ')
        .trim()
        .capitalizeFirst()
        .ifBlank { "Job" }

fun jobStatusLabel(raw: String): String =
    when (raw.lowercase()) {
        "queued" -> "Queued"
        "leased" -> "Processing"
        "delivered" -> "Delivered"
        "cancelled" -> "Cancelled"
        else -> raw.replace('_', ' ').capitalizeFirst().ifBlank { "Unknown" }
    }

fun notificationLabel(job: MeJobDto): String {
    val destination =
        when (job.notifyKind) {
            "ha_notify" -> "phone"
            "speaker_area" -> "speaker"
            "matrix" -> "Matrix"
            "ntfy" -> "ntfy"
            "gotify" -> "Gotify"
            else -> null
        }
    if (job.acknowledgedAt != null && (job.notifyStatus.isNullOrBlank() || job.notifyStatus == "pending")) {
        return "Marked received"
    }
    return when (job.notifyStatus) {
        "pending" -> "Notification pending"
        "sent" ->
            when {
                job.notifyKind == "console" -> "Inbox only"
                destination != null -> "Sent via $destination"
                else -> "Notification sent"
            }
        "failed" -> destination?.let { "Notification failed via $it" } ?: "Notification failed"
        "uncertain" -> "Notification outcome unknown"
        "skipped" -> if (job.speakerPromptUntil != null) "No personal notification sent" else "Inbox only"
        else -> "No notification recorded"
    }
}

fun isAcknowledgeable(job: MeJobDto): Boolean =
    job.status.equals("delivered", ignoreCase = true) &&
        job.acknowledgedAt == null &&
        (job.kind.equals("reminder", ignoreCase = true) || job.kind.equals("timer", ignoreCase = true))

fun canSnooze(job: MeJobDto): Boolean =
    job.status.equals("delivered", ignoreCase = true) &&
        job.kind.equals("reminder", ignoreCase = true) &&
        job.snoozedDueAt == null

fun scheduleIsPaused(
    schedule: MeScheduleDto,
    now: Instant = Instant.now(),
): Boolean {
    val until = schedule.pausedUntil?.let { parseServerInstant(it) } ?: return false
    return until.isAfter(now)
}

fun scheduleCanPause(
    schedule: MeScheduleDto,
    now: Instant = Instant.now(),
): Boolean = !schedule.calendarManaged && !scheduleIsPaused(schedule, now) && schedule.enabled

fun scheduleCanResume(
    schedule: MeScheduleDto,
    now: Instant = Instant.now(),
): Boolean = !schedule.calendarManaged && (scheduleIsPaused(schedule, now) || !schedule.enabled)

fun scheduleStateLabel(
    schedule: MeScheduleDto,
    now: Instant = Instant.now(),
): String =
    when {
        schedule.calendarManaged -> "Calendar"
        scheduleIsPaused(schedule, now) -> "Paused"
        !schedule.enabled -> "Off"
        else -> "On"
    }

fun scheduleRepeatLabel(schedule: MeScheduleDto): String =
    schedule.repeats?.trim()?.takeIf { it.isNotEmpty() }
        ?: schedule.rrule?.trim()?.takeIf { it.isNotEmpty() }
        ?: "Once"

fun scheduleChannelLabel(schedule: MeScheduleDto): String {
    if (schedule.calendarManaged) return "Calendar alarm"
    return when (schedule.channel?.lowercase()) {
        null, "" -> "Person default"
        "phone" -> "Phone"
        "speaker" -> "Speaker"
        "matrix" -> "Matrix"
        "console" -> "Console"
        else -> schedule.channel.orEmpty().capitalizeFirst()
    }
}

fun memoryCategoryLabel(raw: String?): String =
    when (raw?.lowercase()) {
        "fact" -> "Fact"
        "preference" -> "Preference"
        "event" -> "Event"
        "routine" -> "Routine"
        null, "" -> "Memory"
        else -> raw.orEmpty().capitalizeFirst()
    }

fun memorySourceLabel(raw: String?): String =
    when (raw?.lowercase()) {
        "learned" -> "Learned by Biflok"
        "explicit" -> "Saved by you"
        "imported" -> "Imported"
        "curated" -> "Curated"
        null, "" -> "Saved by you"
        else -> raw.orEmpty().capitalizeFirst()
    }

fun memoryStatusLabel(raw: String?): String =
    when (raw?.lowercase()) {
        "active" -> "In use"
        "pending" -> "Waiting for you"
        "rejected" -> "Rejected"
        "forgotten" -> "Forgotten"
        null, "" -> "Memory"
        else -> raw.orEmpty().capitalizeFirst()
    }

private fun String.capitalizeFirst(): String = replaceFirstChar { character -> character.uppercaseChar() }
