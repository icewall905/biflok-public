package org.biflok.android.feature.mailtriage

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.Eyebrow
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme

/**
 * Item detail of 07 §7.5: why, alert, headers, excerpt, history, events, and the actions Correct,
 * Re-run (then Apply or Discard), Retry now and Mark unread. Functional only — no visual design.
 */
@Composable
fun MailTriageItemScreen(
    state: MailTriageItemUiState,
    onRetry: () -> Unit,
    onRefresh: () -> Unit,
    onCorrect: (verdict: String, note: String?, markUnread: Boolean) -> Unit,
    onRerun: () -> Unit,
    onApplyRerun: () -> Unit,
    onDiscardRerun: () -> Unit,
    onRetryNow: () -> Unit,
    onMarkUnread: () -> Unit,
    modifier: Modifier = Modifier,
    onBack: () -> Unit = {},
) {
    var correcting by remember { mutableStateOf(false) }
    var unreadByDefault by remember { mutableStateOf(true) }
    val item = state.item

    // The correct form is drawn after the body in one Box, so it sits on top and receives clicks.
    Box(modifier = Modifier.fillMaxSize()) {
        when {
            state.loading && item == null -> {
                LoadingList(
                    modifier = modifier.fillMaxSize().testTag("mailtriage_item_loading"),
                    rows = 5,
                )
            }
            state.notFound -> {
                ErrorState(
                    message = state.error ?: MAIL_TRIAGE_ITEM_NOT_FOUND_MESSAGE,
                    onRetry = onBack,
                    title = "Message not found",
                    retryLabel = "Back",
                    modifier = modifier.fillMaxSize().testTag("mailtriage_item_not_found"),
                )
            }
            state.error != null && item == null -> {
                ErrorState(
                    message = state.error,
                    onRetry = onRetry,
                    modifier = modifier.fillMaxSize().testTag("mailtriage_item_error"),
                )
            }
            item != null -> {
                ItemBody(
                    state = state,
                    item = item,
                    onBack = onBack,
                    onRetry = onRetry,
                    onRefresh = onRefresh,
                    onCorrect = { correcting = true },
                    onRerun = onRerun,
                    onApplyRerun = onApplyRerun,
                    onDiscardRerun = onDiscardRerun,
                    onRetryNow = onRetryNow,
                    onMarkUnread = onMarkUnread,
                    modifier = modifier,
                )
            }
            else -> {
                ErrorState(
                    message = state.error ?: MAIL_TRIAGE_ITEM_NOT_FOUND_MESSAGE,
                    onRetry = onRetry,
                    modifier = modifier.fillMaxSize().testTag("mailtriage_item_error"),
                )
            }
        }
        if (correcting && item != null) {
            CorrectDialog(
                modifier = Modifier.align(Alignment.TopCenter).padding(12.dp),
                item = item,
                actionRunning = state.actionRunning,
                markUnreadDefault = unreadByDefault,
                onDismiss = { correcting = false },
                onConfirm = { verdict, note, markUnread ->
                    unreadByDefault = markUnread
                    correcting = false
                    onCorrect(verdict, note, markUnread)
                },
            )
        }
    }
}

@Composable
private fun ItemBody(
    state: MailTriageItemUiState,
    item: ItemDetailDto,
    onBack: () -> Unit,
    onRetry: () -> Unit,
    onRefresh: () -> Unit,
    onCorrect: () -> Unit,
    onRerun: () -> Unit,
    onApplyRerun: () -> Unit,
    onDiscardRerun: () -> Unit,
    onRetryNow: () -> Unit,
    onMarkUnread: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val clipboard = LocalClipboardManager.current
    val decision = decisionDisplay(item.decision)
    LazyColumn(
        modifier = modifier.fillMaxSize().testTag("mailtriage_item"),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item(key = "header") {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    TextButton(onClick = onBack, modifier = Modifier.testTag("mailtriage_item_back")) {
                        Text("Back")
                    }
                    TextButton(
                        onClick = onRefresh,
                        enabled = !state.actionRunning && !state.refreshing,
                        modifier = Modifier.testTag("mailtriage_item_refresh"),
                    ) {
                        Text("Refresh")
                    }
                }
                Text(
                    text = item.subject?.ifBlank { null } ?: "(No subject)",
                    style = MaterialTheme.typography.headlineSmall,
                )
                Text(
                    text = senderLabel(item.fromName, item.fromAddr).ifBlank { "Unknown sender" },
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    StatePill(
                        label = decision.label,
                        tone = decision.tone,
                        modifier = Modifier.testTag("mailtriage_item_decision"),
                    )
                    if (item.category != null) StatePill(label = categoryLabel(item.category))
                    if (item.action != null) StatePill(label = actionLabel(item.action))
                    if (item.suspicious) {
                        StatePill(
                            label = "Suspicious",
                            tone = StatePillTone.Failed,
                            modifier = Modifier.testTag("mailtriage_item_suspicious"),
                        )
                    }
                    if (item.corrected) {
                        StatePill(
                            label = "Corrected",
                            tone = StatePillTone.Waiting,
                            modifier = Modifier.testTag("mailtriage_item_corrected"),
                        )
                    }
                }
                if (item.receivedAt != null) RelativeTime(timestamp = item.receivedAt)
            }
        }

        if (state.error != null) {
            item(key = "inline_error") {
                Row(
                    modifier = Modifier.fillMaxWidth().testTag("mailtriage_item_inline_error"),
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
        }
        if (state.notice != null) {
            item(key = "notice") {
                Text(
                    text = state.notice,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.testTag("mailtriage_item_notice"),
                )
            }
        }
        if (state.actionError != null) {
            item(key = "action_error") {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(
                        text = state.actionError,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.testTag("mailtriage_item_action_error"),
                    )
                    if (state.staleAfterAction) {
                        TextButton(
                            onClick = onRefresh,
                            modifier = Modifier.testTag("mailtriage_item_action_reload"),
                        ) {
                            Text("Reload")
                        }
                    }
                }
            }
        }
        if (state.rerun != null) {
            item(key = "rerun") {
                RerunCard(
                    rerun = state.rerun,
                    actionRunning = state.actionRunning,
                    onApply = onApplyRerun,
                    onDiscard = onDiscardRerun,
                )
            }
        }

        item(key = "why") {
            HiveCard(
                modifier = Modifier.fillMaxWidth().testTag("mailtriage_item_why"),
                highlight = item.important == true,
                contentPadding = 4.dp,
            ) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        Eyebrow(text = "Why")
                        ConfidenceMeter(value = item.confidence)
                    }
                    Text(
                        text = item.reason?.ifBlank { null } ?: "No reason was recorded.",
                        style = MaterialTheme.typography.titleMedium,
                        modifier = Modifier.testTag("mailtriage_item_reason"),
                    )
                    KeyValue("Confidence", historyConfidence(item.confidence))
                    KeyValue("Category", categoryLabel(item.category))
                    KeyValue("Decided by", decidedByLabel(item))
                    if (item.upgraded) KeyValue("Safeguard", "Kept important because the model was unsure")
                    if (item.skipReason != null) KeyValue("Skipped", item.skipReason)
                    if (item.lastError != null) KeyValue("Last error", item.lastError)
                    if (item.retryPhase != null || item.attempts > 0) {
                        KeyValue(
                            "Attempts",
                            "${item.attempts}" + (item.retryPhase?.let { " (phase: $it)" } ?: ""),
                        )
                    }
                }
            }
        }

        item(key = "alert") {
            Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_item_alert")) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text(text = "Alert", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                    Text(
                        text =
                            item.notification?.ifBlank { null }
                                ?: if (item.important == true) "No alert text was sent." else "No alert was sent.",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.testTag("mailtriage_item_notification"),
                    )
                    val lines = mailTriageNotifyDetailLines(item.notifyDetail)
                    if (lines.isEmpty()) {
                        KeyValue("Delivery", actionLabel(item.action))
                    } else {
                        lines.forEach { line -> KeyValue("Delivery", line) }
                    }
                }
            }
        }

        item(key = "headers") {
            Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_item_headers")) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(text = "Headers", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                    KeyValue("From", senderLabel(item.fromName, item.fromAddr))
                    if (item.replyTo != null) KeyValue("Reply-to", item.replyTo)
                    KeyValue("To", item.toAddr.orEmpty())
                    KeyValue("Subject", item.subject.orEmpty())
                    KeyValue("Date", item.receivedAt.orEmpty())
                    KeyValue("Message-id", item.messageId.orEmpty())
                    KeyValue("Attachments", if (item.hasAttachments) "Yes" else "No")
                    if (item.linkHosts.isNotEmpty()) KeyValue("Link hosts", item.linkHosts.joinToString(", "))
                    if (item.messageId != null) {
                        TextButton(
                            onClick = { clipboard.setText(AnnotatedString(item.messageId.orEmpty())) },
                            modifier = Modifier.testTag("mailtriage_item_copy_message_id"),
                        ) {
                            Text("Copy message-id")
                        }
                    }
                }
            }
        }

        item(key = "excerpt") {
            var expanded by remember { mutableStateOf(false) }
            Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_item_excerpt")) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(text = "Message", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                    val excerpt = item.bodyExcerpt
                    if (excerpt.isNullOrBlank()) {
                        Text(
                            text = "The excerpt was cleared or could not be read.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    } else {
                        Text(
                            text = if (expanded) excerpt else excerpt.take(EXCERPT_COLLAPSED_CHARS),
                            style = MaterialTheme.typography.bodyMedium,
                            modifier = Modifier.testTag("mailtriage_item_excerpt_text"),
                        )
                        if (excerpt.length > EXCERPT_COLLAPSED_CHARS) {
                            TextButton(
                                onClick = { expanded = !expanded },
                                modifier = Modifier.testTag("mailtriage_item_excerpt_toggle"),
                            ) {
                                Text(if (expanded) "Show less" else "Show the whole excerpt")
                            }
                        }
                    }
                }
            }
        }

        if (item.decisions.isNotEmpty()) {
            item(key = "history_title") { SectionTitle("History") }
            items(item.decisions, key = { "decision_${it.id}" }) { entry ->
                DecisionHistoryRow(entry)
            }
        }
        if (item.events.isNotEmpty()) {
            item(key = "events_title") { SectionTitle("Events") }
            items(item.events, key = { "event_${it.id}" }) { event ->
                EventRow(event)
            }
        }

        item(key = "actions") {
            ActionsCard(
                state = state,
                onCorrect = onCorrect,
                onRerun = onRerun,
                onRetryNow = onRetryNow,
                onMarkUnread = onMarkUnread,
            )
        }
    }
}

const val EXCERPT_COLLAPSED_CHARS = 400

@Composable
private fun ActionsCard(
    state: MailTriageItemUiState,
    onCorrect: () -> Unit,
    onRerun: () -> Unit,
    onRetryNow: () -> Unit,
    onMarkUnread: () -> Unit,
) {
    val busy = state.actionRunning
    val hasRerun = state.rerun != null
    Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_item_actions")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(text = "Actions", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = onCorrect,
                    enabled = state.canCorrect && !busy,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("mailtriage_item_correct"),
                ) {
                    Text("Correct")
                }
                OutlinedButton(
                    onClick = onRerun,
                    enabled = !busy && !hasRerun && state.item?.state != "processing",
                    modifier = Modifier.heightIn(min = 48.dp).testTag("mailtriage_item_rerun"),
                ) {
                    Text("Re-run")
                }
                OutlinedButton(
                    onClick = onRetryNow,
                    enabled = state.canRetry && !busy,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("mailtriage_item_retry_now"),
                ) {
                    Text("Retry now")
                }
                OutlinedButton(
                    onClick = onMarkUnread,
                    enabled = state.canMarkUnread && !busy,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("mailtriage_item_mark_unread"),
                ) {
                    Text("Mark unread")
                }
            }
            if (busy) {
                Text(
                    text = "Working…",
                    style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.testTag("mailtriage_item_action_running"),
                )
            }
        }
    }
}

@Composable
private fun RerunCard(
    rerun: MailTriageRerunResult,
    actionRunning: Boolean,
    onApply: () -> Unit,
    onDiscard: () -> Unit,
) {
    Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_item_rerun_result")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(text = "Re-run result", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
            Text(
                text = "Not applied yet. Apply to replace the current decision and act on it.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            rerunDiffLines(rerun.before, rerun.decision).forEach { line ->
                Text(text = line, style = MaterialTheme.typography.bodyMedium)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = onApply,
                    enabled = !actionRunning,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("mailtriage_item_apply"),
                ) {
                    Text("Apply")
                }
                TextButton(
                    onClick = onDiscard,
                    enabled = !actionRunning,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("mailtriage_item_discard"),
                ) {
                    Text("Discard")
                }
            }
        }
    }
}

/** 07 §7.5: the Correct dialog is part of the page, not a separate window. */
@Composable
private fun CorrectDialog(
    item: ItemDetailDto,
    actionRunning: Boolean,
    markUnreadDefault: Boolean,
    onDismiss: () -> Unit,
    onConfirm: (verdict: String, note: String?, markUnread: Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    // Start on the opposite of what Postmaster decided: the user is correcting it.
    var verdict by remember { mutableStateOf(if (item.important == true) VERDICT_NOT_IMPORTANT else VERDICT_IMPORTANT) }
    var note by remember { mutableStateOf("") }
    var markUnread by remember { mutableStateOf(markUnreadDefault) }
    // An in-page, highlighted card rather than a modal: it stays in the scroll with the message it
    // corrects, so the reason and the excerpt can be read while choosing the verdict.
    HiveCard(modifier = modifier.fillMaxWidth().testTag("mailtriage_correct_dialog"), highlight = true, contentPadding = 4.dp) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = "Correct this decision",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                text = "Postmaster decided: ${verdictLabel(item.important)}. What should it have been?",
                style = MaterialTheme.typography.bodyMedium,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                VerdictOption(
                    label = "Important",
                    selected = verdict == VERDICT_IMPORTANT,
                    onClick = { verdict = VERDICT_IMPORTANT },
                    tag = "mailtriage_correct_important",
                )
                VerdictOption(
                    label = "Not important",
                    selected = verdict == VERDICT_NOT_IMPORTANT,
                    onClick = { verdict = VERDICT_NOT_IMPORTANT },
                    tag = "mailtriage_correct_not_important",
                )
            }
            OutlinedTextField(
                value = note,
                onValueChange = { note = it },
                modifier = Modifier.fillMaxWidth().testTag("mailtriage_correct_note"),
                label = { Text("Note (optional)") },
                minLines = 2,
            )
            VerdictOption(
                label = "Also mark unread",
                selected = markUnread,
                onClick = { markUnread = !markUnread },
                tag = "mailtriage_correct_mark_unread",
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = { onConfirm(verdict, note.trim().ifBlank { null }, markUnread) },
                    enabled = !actionRunning,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("mailtriage_correct_confirm"),
                ) {
                    Text("Save")
                }
                TextButton(
                    onClick = onDismiss,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("mailtriage_correct_cancel"),
                ) {
                    Text("Cancel")
                }
            }
        }
    }
}

/** A choice with no ripple animation, so it stays usable in previews and tests alike. */
@Composable
private fun VerdictOption(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
    tag: String,
) {
    if (selected) {
        Button(
            onClick = onClick,
            modifier = Modifier.heightIn(min = 48.dp).testTag(tag),
        ) {
            Text(label)
        }
    } else {
        OutlinedButton(
            onClick = onClick,
            modifier = Modifier.heightIn(min = 48.dp).testTag(tag),
        ) {
            Text(label)
        }
    }
}

@Composable
private fun DecisionHistoryRow(decision: DecisionDto) {
    Column(
        modifier = Modifier.fillMaxWidth().testTag("mailtriage_history_${decision.id}"),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = decisionHistoryLabel(decision),
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier.weight(1f),
            )
            if (decision.at != null) RelativeTime(timestamp = decision.at)
        }
        Text(
            text =
                listOfNotNull(
                    verdictLabel(decision.important),
                    categoryLabel(decision.category),
                    historyConfidence(decision.confidence),
                ).joinToString(" · "),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        if (!decision.reason.isNullOrBlank()) {
            Text(
                text = decision.reason.orEmpty(),
                style = MaterialTheme.typography.bodySmall,
                maxLines = 3,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun EventRow(event: ItemEventDto) {
    val detail = eventDetailLine(event.detail)
    Row(
        modifier = Modifier.fillMaxWidth().testTag("mailtriage_event_${event.id}"),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Text(
            text = eventKindLabel(event.kind),
            style = MaterialTheme.typography.bodySmall,
            modifier = Modifier.weight(1f),
        )
        if (detail.isNotBlank()) {
            Text(
                text = detail,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.weight(1f),
            )
        }
        if (event.at != null) RelativeTime(timestamp = event.at)
    }
}

@Composable
private fun KeyValue(
    label: String,
    value: String,
) {
    if (value.isBlank()) return
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            text = label,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text(text = value, style = MaterialTheme.typography.bodySmall)
    }
}

@Composable
private fun SectionTitle(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.titleMedium,
        fontWeight = FontWeight.SemiBold,
        modifier = Modifier.padding(top = 6.dp),
    )
}

/** "Model (gpt-test)", "Trusted sender", "Rule", "You". */
fun decidedByLabel(item: ItemDetailDto): String =
    when (item.decidedBy.orEmpty().lowercase()) {
        "model" -> item.modelName?.takeIf { it.isNotBlank() }?.let { "Model ($it)" } ?: "Model"
        "rule" -> "Rule"
        "trusted_sender", "trusted" -> "Trusted sender"
        "user" -> "You"
        "" -> if (item.corrected) "You" else "—"
        else -> item.decidedBy.orEmpty()
    }

@Preview(showBackground = true)
@Composable
private fun MailTriageItemScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MailTriageItemScreen(
            state =
                MailTriageItemUiState(
                    loading = false,
                    item =
                        ItemDetailDto(
                            id = 9001,
                            receivedAt = "2026-12-19T11:58:00Z",
                            fromName = "Ada",
                            fromAddr = "ada@example.net",
                            subject = "Lunch on Friday?",
                            state = "done",
                            decision = "important",
                            important = true,
                            confidence = 0.91,
                            category = "personal",
                            action = "notified",
                            reason = "A personal message from someone the user knows.",
                            notification = "Ada asks about lunch on Friday.",
                        ),
                ),
            onRetry = {},
            onRefresh = {},
            onCorrect = { _, _, _ -> },
            onRerun = {},
            onApplyRerun = {},
            onDiscardRerun = {},
            onRetryNow = {},
            onMarkUnread = {},
        )
    }
}
