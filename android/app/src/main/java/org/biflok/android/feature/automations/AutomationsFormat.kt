package org.biflok.android.feature.automations

import org.biflok.android.core.ui.StatePillTone

data class AutomationStateDisplay(
    val label: String,
    val tone: StatePillTone,
)

private val weekDays =
    mapOf(
        "MO" to "Mon",
        "TU" to "Tue",
        "WE" to "Wed",
        "TH" to "Thu",
        "FR" to "Fri",
        "SA" to "Sat",
        "SU" to "Sun",
    )

fun parseAutomationRrule(rule: String?): Map<String, String> {
    val parts = mutableMapOf<String, String>()
    rule.orEmpty().replace(Regex("^RRULE:", RegexOption.IGNORE_CASE), "").split(';').forEach { piece ->
        val pair = piece.split('=', limit = 2)
        if (pair.size == 2) {
            parts[pair[0].trim().uppercase()] = pair[1].trim().uppercase()
        }
    }
    return parts
}

private fun hhmm(
    hour: String?,
    minute: String?,
): String? {
    if (hour == null) return null
    val firstHour = hour.substringBefore(',')
    val firstMinute = (minute ?: "0").substringBefore(',')
    if (firstHour.toIntOrNull() == null || firstMinute.toIntOrNull() == null) return null
    return "${firstHour.padStart(2, '0')}:${firstMinute.padStart(2, '0')}"
}

/** "Every day at 09:00", "Every 2 hours", "Mon and Thu at 18:30", "Only when you run it". */
fun triggerWords(trigger: AutomationTriggerDto?): String {
    if (trigger == null) return "No trigger"
    return when (trigger.type?.lowercase()) {
        "manual" -> "Only when you run it"
        "webhook" -> "When its webhook is called"
        "ha_state" -> "When a Home Assistant state changes"
        "mail" -> "When mail arrives (coming later)"
        "after" -> "After another automation (coming later)"
        "schedule", null -> scheduleWords(trigger.rrule)
        else -> "On a custom schedule"
    }
}

private fun scheduleWords(rrule: String?): String {
    val parts = parseAutomationRrule(rrule)
    if (parts.isEmpty()) return "No trigger"
    val interval = parts["INTERVAL"]?.toIntOrNull()?.takeIf { it > 0 } ?: 1
    val at = hhmm(parts["BYHOUR"], parts["BYMINUTE"])
    return when (parts["FREQ"]) {
        "MINUTELY" -> if (interval == 1) "Every minute" else "Every $interval minutes"
        "HOURLY" -> if (interval == 1) "Every hour" else "Every $interval hours"
        "DAILY" -> {
            val days = if (interval == 1) "Every day" else "Every $interval days"
            if (at != null) "$days at $at" else days
        }
        "WEEKLY" -> {
            val days =
                parts["BYDAY"]
                    .orEmpty()
                    .split(',')
                    .filter { it.isNotBlank() }
                    .map { weekDays[it] ?: it }
            val which =
                when {
                    days.isEmpty() -> "Every week"
                    days.size == 7 -> "Every day"
                    else -> days.joinToString(if (days.size == 2) " and " else ", ")
                }
            if (at != null) "$which at $at" else which
        }
        "MONTHLY" -> if (at != null) "Every month at $at" else "Every month"
        else -> "On a custom schedule"
    }
}

private val deliveryWords =
    mapOf(
        "notify" to "tells you",
        "silent" to "keeps the result quietly",
        "inbox" to "puts it in your inbox",
        "speak" to "says it out loud",
    )

private val conditionWords =
    mapOf(
        "change" to "when there is something new",
        "match" to "when it finds a match",
        "always" to "every time",
    )

/** "Scout runs every day at 09:00 and tells you when there is something new." */
fun plainSummary(
    automation: AutomationDto,
    beeName: String = automation.beeId,
): String {
    val whenText = triggerWords(automation.trigger)
    val runs =
        when (automation.trigger?.type?.lowercase()) {
            "manual" -> "runs only when you start it"
            "webhook" -> "runs when its webhook is called"
            else -> "runs ${whenText.replaceFirstChar { it.lowercaseChar() }}"
        }
    val mode = automation.delivery?.mode?.lowercase() ?: "notify"
    if (mode == "silent") return "$beeName $runs and keeps the result quietly."
    val delivery = deliveryWords[mode] ?: "tells you"
    val condition = conditionWords[automation.condition?.lowercase()] ?: ""
    return "$beeName $runs and $delivery $condition.".replace(Regex("\\s+\\."), ".")
}

fun automationStatusDisplay(status: String): AutomationStateDisplay =
    when (status.lowercase()) {
        "active" -> AutomationStateDisplay("Active", StatePillTone.Working)
        "paused" -> AutomationStateDisplay("Paused", StatePillTone.Idle)
        "done" -> AutomationStateDisplay("Finished", StatePillTone.Idle)
        "failed" -> AutomationStateDisplay("Failed", StatePillTone.Failed)
        "needs_you" -> AutomationStateDisplay("Needs you", StatePillTone.Waiting)
        else -> AutomationStateDisplay(status.ifBlank { "Unknown" }, StatePillTone.Neutral)
    }

fun runOutcomeDisplay(outcome: String): AutomationStateDisplay =
    when (outcome.lowercase()) {
        "success" -> AutomationStateDisplay("Finished", StatePillTone.Info)
        "failed" -> AutomationStateDisplay("Failed", StatePillTone.Failed)
        "budget_exceeded" -> AutomationStateDisplay("Ran out of budget", StatePillTone.Failed)
        "skipped" -> AutomationStateDisplay("Skipped", StatePillTone.Waiting)
        "cancelled" -> AutomationStateDisplay("Cancelled", StatePillTone.Waiting)
        else -> AutomationStateDisplay(outcome.ifBlank { "Unknown" }, StatePillTone.Neutral)
    }

fun lastOutcomeDisplay(automation: AutomationDto): AutomationStateDisplay {
    val outcome =
        automation.lastOutcome?.takeIf { it.isNotBlank() }
            ?: if ((automation.consecutiveFailures ?: 0) > 0) "failed" else "success"
    return runOutcomeDisplay(outcome)
}

/** Needs-you first, then active, then the rest; newest change first within a group. */
fun sortAutomations(items: List<AutomationDto>): List<AutomationDto> {
    val rank = mapOf("needs_you" to 0, "failed" to 1, "active" to 2, "paused" to 3, "done" to 4)
    return items.sortedWith(
        compareBy<AutomationDto> { rank[it.status.lowercase()] ?: 5 }
            .thenByDescending { it.updatedAt.orEmpty() }
            .thenByDescending { it.id },
    )
}

fun durationLabel(ms: Double?): String {
    if (ms == null || ms.isNaN() || ms < 0) return ""
    val value = ms.toLong()
    return when {
        value < 1_000 -> "$value ms"
        value < 60_000 ->
            if (value < 10_000) {
                String.format(java.util.Locale.US, "%.1f s", value / 1000.0)
            } else {
                "${value / 1000} s"
            }
        else -> "${value / 60_000} min ${(value % 60_000) / 1000} s"
    }
}

/** Server origin without `/admin/api`, for resolving relative avatar URLs. */
fun automationServerOrigin(serverUrl: String?): String? {
    val trimmed = serverUrl?.trim()?.trimEnd('/').orEmpty()
    if (trimmed.isEmpty()) return null
    val base = trimmed.removeSuffix("/admin/api").trimEnd('/')
    return base.ifEmpty { null }
}
