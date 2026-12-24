package org.biflok.android.feature.mailtriage

import org.biflok.android.core.ui.StatePillTone
import java.util.Locale

data class MailTriageStateDisplay(
    val label: String,
    val tone: StatePillTone,
)

/** The item `decision` the server computes (05 §5.1) as words for a pill. */
fun decisionDisplay(decision: String?): MailTriageStateDisplay =
    when (decision.orEmpty().lowercase()) {
        "important" -> MailTriageStateDisplay("Important", StatePillTone.Info)
        "upgraded" -> MailTriageStateDisplay("Uncertain: kept important", StatePillTone.Waiting)
        "not_important" -> MailTriageStateDisplay("Not important", StatePillTone.Idle)
        "deferred" -> MailTriageStateDisplay("Needs review", StatePillTone.Failed)
        "skipped" -> MailTriageStateDisplay("Skipped", StatePillTone.Neutral)
        "pending" -> MailTriageStateDisplay("Pending", StatePillTone.Working)
        else -> MailTriageStateDisplay(decision?.takeIf { it.isNotBlank() } ?: "Unknown", StatePillTone.Neutral)
    }

/** The item `action` (02 §2.2) as words. */
fun actionLabel(action: String?): String =
    when (action.orEmpty().lowercase()) {
        "marked_read" -> "Marked read"
        "notified" -> "Alert sent"
        "notified_failed" -> "Alert failed"
        "dry_run" -> "Dry run"
        "none" -> "No action"
        else -> action?.takeIf { it.isNotBlank() } ?: "No action"
    }

/** The item `category` (04 §4.4) as a capitalised word; unknown categories pass through. */
fun categoryLabel(category: String?): String =
    when (category.orEmpty().lowercase()) {
        "security" -> "Security"
        "financial" -> "Financial"
        "work" -> "Work"
        "personal" -> "Personal"
        "health" -> "Health"
        "appointment" -> "Appointment"
        "delivery" -> "Delivery"
        "infrastructure" -> "Infrastructure"
        "marketing" -> "Marketing"
        "newsletter" -> "Newsletter"
        "social" -> "Social"
        "spam" -> "Spam"
        "other" -> "Other"
        "" -> "Uncategorised"
        else -> category.orEmpty()
    }

/** "97%", "80%", "—" when unknown; one decimal below 100 only when it is not a whole number. */
fun confidencePct(confidence: Double?): String {
    if (confidence == null || confidence.isNaN()) return "—"
    val pct = (confidence.coerceIn(0.0, 1.0) * 100)
    val rounded = Math.round(pct * 10) / 10.0
    return if (rounded == Math.floor(rounded)) {
        "${rounded.toInt()}%"
    } else {
        String.format(Locale.US, "%.1f%%", rounded)
    }
}

/** The profile `status` of 05 §5.1 as words for a pill. */
fun profileStatusDisplay(status: String?): MailTriageStateDisplay =
    when (status.orEmpty().lowercase()) {
        "active" -> MailTriageStateDisplay("Active", StatePillTone.Working)
        "dry_run" -> MailTriageStateDisplay("Dry run", StatePillTone.Info)
        "paused" -> MailTriageStateDisplay("Paused", StatePillTone.Idle)
        "error" -> MailTriageStateDisplay("Error", StatePillTone.Failed)
        else -> MailTriageStateDisplay(status?.takeIf { it.isNotBlank() } ?: "Unknown", StatePillTone.Neutral)
    }

/** "from Name <addr>", falling back to whichever part is present. */
fun senderLabel(
    name: String?,
    addr: String?,
): String {
    val cleanName = name?.trim().orEmpty()
    val cleanAddr = addr?.trim().orEmpty()
    return when {
        cleanName.isEmpty() && cleanAddr.isEmpty() -> ""
        cleanName.isEmpty() -> cleanAddr
        cleanAddr.isEmpty() -> cleanName
        else -> "$cleanName <$cleanAddr>"
    }
}

/** The range label the overview selector shows. */
fun rangeLabel(range: String?): String =
    when (range.orEmpty().lowercase()) {
        "24h" -> "Last 24 hours"
        "7d" -> "Last 7 days"
        "30d" -> "Last 30 days"
        else -> range?.takeIf { it.isNotBlank() } ?: "Last 7 days"
    }
