package org.biflok.android.feature.hive

import org.biflok.android.core.ui.StatePillTone
import java.util.Locale

data class StateDisplay(
    val label: String,
    val tone: StatePillTone,
)

private val workingStates =
    setOf(
        "running",
        "probing",
        "probe_changed",
        "probe_quiet",
        "in_team",
        "researching",
        "posting",
        "pottering",
    )

fun isWorkingState(state: String): Boolean = state.lowercase() in workingStates

fun beeStateDisplay(state: String): StateDisplay =
    when (state.lowercase()) {
        "running", "probing", "probe_changed", "probe_quiet", "in_team", "researching", "posting", "pottering" -> {
            StateDisplay("Working", StatePillTone.Working)
        }
        "needs_you" -> StateDisplay("Waiting", StatePillTone.Waiting)
        "failed", "error" -> StateDisplay("Failed", StatePillTone.Failed)
        else -> StateDisplay("Idle", StatePillTone.Idle)
    }

fun beeActivityLine(bee: HiveBee): String {
    val text =
        bee.text
            .replace(Regex("\\s+"), " ")
            .trim()
            .takeIf { it.isNotEmpty() }
    val base =
        when (bee.state.lowercase()) {
            // While it runs, the server's text can still be the previous run's result; the title never is.
            "running" -> bee.automationTitle?.trim()?.takeIf { it.isNotEmpty() } ?: text ?: "Working on it…"
            "probing" -> text ?: "Checking for changes…"
            "probe_changed" -> text ?: "Spotted a change"
            "probe_quiet" -> text ?: "Checked, nothing new"
            "in_team" -> text ?: "Talking it over with a team…"
            "researching" -> text ?: "Reading sources…"
            "posting" -> text ?: "Writing on the board…"
            "pottering" -> text ?: "Pottering about"
            "asleep" -> text ?: "Asleep"
            "paused" -> text ?: "Paused"
            "needs_you" -> if (text != null) "Needs a look: $text" else "Something failed – take a look"
            "done" -> text ?: "Finished its last job"
            else -> {
                when {
                    text != null -> "Last: $text"
                    bee.automations > 0 -> "Resting between jobs"
                    else -> "Ready when you are"
                }
            }
        }
    val mood =
        bee.mood
            ?.replace(Regex("\\s+"), " ")
            ?.trim()
            ?.takeIf { it.isNotEmpty() && !it.equals("content", ignoreCase = true) && bee.state != "needs_you" }
    return if (mood != null) "$base · feeling $mood" else base
}

fun roleName(role: String?): String {
    val value = role?.trim().orEmpty()
    if (value.isEmpty()) return ""
    return value.replaceFirstChar { it.titlecase() }
}

/** Server origin without `/admin/api`, for resolving relative avatar URLs. */
fun serverOrigin(serverUrl: String?): String? {
    val trimmed = serverUrl?.trim()?.trimEnd('/').orEmpty()
    if (trimmed.isEmpty()) return null
    val base = trimmed.removeSuffix("/admin/api").trimEnd('/')
    return base.ifEmpty { null }
}

fun durationLabel(ms: Double?): String {
    if (ms == null || ms.isNaN() || ms < 0) return ""
    val value = ms.toLong()
    return when {
        value < 1_000 -> "$value ms"
        value < 60_000 ->
            if (value < 10_000) {
                String.format(Locale.US, "%.1f s", value / 1000.0)
            } else {
                "${value / 1000} s"
            }
        else -> "${value / 60_000} min ${(value % 60_000) / 1000} s"
    }
}

fun runOutcomeDisplay(outcome: String): StateDisplay =
    when (outcome.lowercase()) {
        "success" -> StateDisplay("Finished", StatePillTone.Info)
        "failed" -> StateDisplay("Failed", StatePillTone.Failed)
        "budget_exceeded" -> StateDisplay("Ran out of budget", StatePillTone.Failed)
        "skipped" -> StateDisplay("Skipped", StatePillTone.Waiting)
        "cancelled" -> StateDisplay("Cancelled", StatePillTone.Waiting)
        else -> StateDisplay(outcome.ifBlank { "Unknown" }, StatePillTone.Neutral)
    }

fun automationStatusDisplay(status: String): StateDisplay =
    when (status.lowercase()) {
        "active" -> StateDisplay("Active", StatePillTone.Working)
        "paused" -> StateDisplay("Paused", StatePillTone.Idle)
        "done" -> StateDisplay("Finished", StatePillTone.Idle)
        "failed" -> StateDisplay("Failed", StatePillTone.Failed)
        "needs_you" -> StateDisplay("Needs you", StatePillTone.Waiting)
        else -> StateDisplay(status.ifBlank { "Unknown" }, StatePillTone.Neutral)
    }

private val weekDays = mapOf("MO" to "Mon", "TU" to "Tue", "WE" to "Wed", "TH" to "Thu", "FR" to "Fri", "SA" to "Sat", "SU" to "Sun")

fun triggerWords(trigger: AutomationTrigger?): String {
    if (trigger == null) return "No trigger"
    return when (trigger.type?.lowercase()) {
        "manual" -> "Only when you run it"
        "webhook" -> "When its webhook is called"
        "schedule" -> scheduleWords(trigger.rrule)
        else -> "Custom trigger"
    }
}

private fun scheduleWords(rrule: String?): String {
    val parts = mutableMapOf<String, String>()
    rrule.orEmpty().removePrefix("RRULE:").split(';').forEach { piece ->
        val pair = piece.split('=', limit = 2)
        if (pair.size == 2) parts[pair[0].trim().uppercase()] = pair[1].trim().uppercase()
    }
    if (parts.isEmpty()) return "On a schedule"
    val interval = parts["INTERVAL"]?.toIntOrNull()?.takeIf { it > 0 } ?: 1
    val hour = parts["BYHOUR"]?.substringBefore(',')
    val minute = (parts["BYMINUTE"] ?: "0").substringBefore(',')
    val at =
        if (hour != null && hour.toIntOrNull() != null && minute.toIntOrNull() != null) {
            " at ${hour.padStart(2, '0')}:${minute.padStart(2, '0')}"
        } else {
            ""
        }
    return when (parts["FREQ"]) {
        "MINUTELY" -> if (interval == 1) "Every minute" else "Every $interval minutes"
        "HOURLY" -> if (interval == 1) "Every hour" else "Every $interval hours"
        "DAILY" -> (if (interval == 1) "Every day" else "Every $interval days") + at
        "WEEKLY" -> {
            val days =
                parts["BYDAY"]
                    .orEmpty()
                    .split(',')
                    .filter { it.isNotBlank() }
                    .map { weekDays[it] ?: it }
            val whenPart =
                when {
                    days.isEmpty() -> "Every week"
                    days.size == 7 -> "Every day"
                    else -> days.joinToString(if (days.size == 2) " and " else ", ")
                }
            whenPart + at
        }
        "MONTHLY" -> "Every month$at"
        else -> "On a custom schedule"
    }
}

fun parseRruleTime(rrule: String?): String? {
    val parts =
        rrule
            .orEmpty()
            .removePrefix("RRULE:")
            .split(';')
            .mapNotNull { piece ->
                val pair = piece.split('=', limit = 2)
                if (pair.size == 2) pair[0].trim().uppercase() to pair[1].trim() else null
            }.toMap()
    val hour = parts["BYHOUR"]?.substringBefore(',')?.toIntOrNull() ?: return null
    val minute = (parts["BYMINUTE"] ?: "0").substringBefore(',').toIntOrNull() ?: return null
    return String.format(Locale.US, "%02d:%02d", hour, minute)
}
