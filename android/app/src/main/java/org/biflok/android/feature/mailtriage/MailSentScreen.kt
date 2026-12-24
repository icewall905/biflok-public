package org.biflok.android.feature.mailtriage

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.Send
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors

/** 02 §2.1 `kind` → the words the Sent list shows. */
internal fun sentKindLabel(kind: String): String =
    when (kind) {
        "reply" -> "Reply"
        "reply_all" -> "Reply all"
        "forward" -> "Forward"
        "new" -> "New mail"
        else -> kind
    }

/** 02 §2.1 `origin` → where the mail was sent from. */
internal fun sentOriginLabel(origin: String): String =
    when (origin) {
        "console" -> "Console"
        "android" -> "Android"
        "matrix" -> "Matrix"
        "chat" -> "Chat"
        "voice" -> "Voice"
        else -> origin
    }

/** 02 §2.1 `composed_by`: the person or Postmaster. */
internal fun sentComposedByLabel(composedBy: String): String =
    when (composedBy) {
        "person" -> "You"
        "postmaster" -> "Postmaster"
        else -> composedBy
    }

private fun sentStatusPill(status: String): Pair<String, StatePillTone> =
    when (status) {
        "sent" -> "Sent" to StatePillTone.Idle
        "failed" -> "Failed" to StatePillTone.Failed
        "refused" -> "Refused" to StatePillTone.Waiting
        else -> status to StatePillTone.Neutral
    }

private fun sentRowIcon(composedBy: String): ImageVector =
    if (composedBy == "postmaster") Icons.Outlined.AutoAwesome else Icons.AutoMirrored.Outlined.Send

/**
 * The Sent list (04 §4.4 on Android, 04 §4.6): when, to, subject, kind, origin, composed by,
 * status and saved to Sent; a tap opens the row's excerpt and, for a Postmaster reply, the
 * instruction it was given.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MailSentScreen(
    state: MailSentUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onToggle: (Long) -> Unit,
    onLoadMore: () -> Unit,
    onRetryLoadMore: () -> Unit,
    modifier: Modifier = Modifier,
    onSelectTab: (MailTab) -> Unit = {},
) {
    PullToRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = onRefresh,
        modifier = modifier.fillMaxSize().testTag("mail_sent_screen"),
    ) {
        LazyColumn(
            modifier = Modifier.fillMaxSize().testTag("mail_sent"),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            item(key = "tabs") {
                MailTopTabs(selected = MailTab.Sent, onSelect = onSelectTab)
            }
            item(key = "header") {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(text = "Mail", style = MaterialTheme.typography.headlineLarge)
                    Text(
                        text = "Mail Biflok sent for you, newest first.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    if (state.error != null && state.rows.isNotEmpty()) {
                        Row(
                            modifier = Modifier.fillMaxWidth().testTag("mail_sent_inline_error"),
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
            }
            when {
                state.loading -> {
                    item(key = "loading") {
                        LoadingList(modifier = Modifier.testTag("mail_sent_loading"), rows = 5)
                    }
                }
                state.error != null && state.rows.isEmpty() -> {
                    item(key = "error") {
                        ErrorState(
                            message = state.error,
                            onRetry = onRetry,
                            modifier = Modifier.testTag("mail_sent_error"),
                        )
                    }
                }
                state.rows.isEmpty() -> {
                    item(key = "empty") {
                        EmptyState(
                            title = "Nothing sent yet",
                            message = "Mail you or Postmaster send from Biflok shows up here.",
                            icon = Icons.AutoMirrored.Outlined.Send,
                            actionLabel = "Refresh",
                            onAction = onRefresh,
                            modifier = Modifier.testTag("mail_sent_empty"),
                        )
                    }
                }
                else -> {
                    items(state.rows, key = { "sent_${it.id}" }) { row ->
                        SentRow(row = row, open = state.openId == row.id, onToggle = onToggle)
                    }
                    if (state.hasMore) {
                        item(key = "more") {
                            Column(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalAlignment = Alignment.CenterHorizontally,
                            ) {
                                if (state.loadingMore) {
                                    Text(
                                        text = "Loading more…",
                                        style = MaterialTheme.typography.bodySmall,
                                        modifier = Modifier.testTag("mail_sent_loading_more"),
                                    )
                                } else {
                                    TextButton(onClick = onLoadMore, modifier = Modifier.testTag("mail_sent_load_more")) {
                                        Text("Load more")
                                    }
                                }
                                if (state.loadMoreError != null) {
                                    Text(
                                        text = state.loadMoreError,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.error,
                                        modifier = Modifier.testTag("mail_sent_load_more_error"),
                                    )
                                    TextButton(onClick = onRetryLoadMore) { Text("Try again") }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SentRow(
    row: SentMailDto,
    open: Boolean,
    onToggle: (Long) -> Unit,
) {
    val (statusLabel, statusTone) = sentStatusPill(row.status)
    val line = LocalBiflokColors.current.line
    Surface(
        onClick = { onToggle(row.id) },
        modifier = Modifier.fillMaxWidth().testTag("mail_sent_row_${row.id}"),
        shape = MaterialTheme.shapes.medium,
        color =
            if (open) {
                MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.45f)
            } else {
                MaterialTheme.colorScheme.surface
            },
        border =
            BorderStroke(
                1.dp,
                if (open) MaterialTheme.colorScheme.primary.copy(alpha = 0.3f) else line,
            ),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.Top,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Box(
                    modifier =
                        Modifier
                            .size(34.dp)
                            .clip(CircleShape)
                            .background(MaterialTheme.colorScheme.secondaryContainer),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        imageVector = sentRowIcon(row.composedBy),
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSecondaryContainer,
                        modifier = Modifier.size(18.dp),
                    )
                }
                Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            text = row.subject.ifBlank { "(No subject)" },
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f).testTag("mail_sent_subject_${row.id}"),
                        )
                        row.createdAt?.let { RelativeTime(timestamp = it) }
                    }
                    Text(
                        text = "To: ${sentRecipientsText(row).ifBlank { "—" }}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.testTag("mail_sent_to_${row.id}"),
                    )
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        StatePill(label = statusLabel, tone = statusTone, modifier = Modifier.testTag("mail_sent_status_${row.id}"))
                        StatePill(label = sentKindLabel(row.kind))
                        StatePill(label = sentOriginLabel(row.origin))
                        StatePill(label = sentComposedByLabel(row.composedBy))
                        if (row.status == "sent" && !row.savedToSent) {
                            StatePill(
                                label = "Not saved to Sent",
                                tone = StatePillTone.Waiting,
                                modifier = Modifier.testTag("mail_sent_not_saved_${row.id}"),
                            )
                        }
                    }
                }
            }
            if (open) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(start = 44.dp).testTag("mail_sent_detail_${row.id}"),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    sentMailFailureText(row)?.let { failure ->
                        Text(
                            text = failure,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.testTag("mail_sent_error_${row.id}"),
                        )
                    }
                    if (row.composedBy == "postmaster" && !row.instruction.isNullOrBlank()) {
                        Text(
                            text = "You asked: ${row.instruction}",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.testTag("mail_sent_instruction_${row.id}"),
                        )
                    }
                    Text(
                        text = row.bodyExcerpt?.ifBlank { null } ?: "No text kept for this mail.",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.testTag("mail_sent_excerpt_${row.id}"),
                    )
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun MailSentScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MailSentScreen(
            state =
                MailSentUiState(
                    loading = false,
                    rows =
                        listOf(
                            SentMailDto(
                                id = 501,
                                kind = "reply",
                                origin = "android",
                                composedBy = "person",
                                toAddrs = listOf("ada@example.net"),
                                subject = "Re: Lunch on Friday?",
                                bodyExcerpt = "Yes, Friday works for me.",
                                status = "sent",
                                savedToSent = true,
                                createdAt = "2026-12-19T12:30:00Z",
                            ),
                        ),
                    openId = 501,
                ),
            onRefresh = {},
            onRetry = {},
            onToggle = {},
            onLoadMore = {},
            onRetryLoadMore = {},
        )
    }
}
