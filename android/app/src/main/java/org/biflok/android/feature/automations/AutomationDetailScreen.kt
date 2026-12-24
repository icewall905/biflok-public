package org.biflok.android.feature.automations

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.nav.consoleUrl
import org.biflok.android.core.nav.openConsoleInBrowser
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.theme.BiflokTheme

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AutomationDetailScreen(
    state: AutomationDetailUiState,
    onRetry: () -> Unit,
    onRefresh: () -> Unit,
    onAction: (AutomationAction) -> Unit,
    onRunClick: (Long) -> Unit,
    onLoadMoreRuns: () -> Unit,
    onRetryRuns: () -> Unit,
    modifier: Modifier = Modifier,
    serverUrl: String? = null,
    onEditInConsole: (() -> Unit)? = null,
) {
    val context = LocalContext.current
    val origin = remember(serverUrl) { automationServerOrigin(serverUrl) }
    var pendingAction by remember { mutableStateOf<AutomationAction?>(null) }

    pendingAction?.let { action ->
        val copy = confirmCopy(action)
        ConfirmDialog(
            title = copy.title,
            message = copy.message,
            confirmLabel = copy.confirmLabel,
            tone = copy.tone,
            onConfirm = {
                pendingAction = null
                onAction(action)
            },
            onDismiss = { pendingAction = null },
        )
    }

    val automation = state.automation
    when {
        state.loading && automation == null -> {
            LoadingList(
                modifier = modifier.testTag("automation_detail_loading"),
                rows = 4,
            )
            return
        }
        state.error != null && automation == null -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.testTag("automation_detail_error"),
            )
            return
        }
        automation == null -> {
            ErrorState(
                message = "Automation not found.",
                onRetry = onRetry,
                modifier = modifier.testTag("automation_detail_error"),
            )
            return
        }
    }

    val status = automationStatusDisplay(automation.status)
    val paused = automation.status.equals("paused", ignoreCase = true)
    val busy = state.action != null
    val runs = if (state.runs.isNotEmpty()) state.runs else automation.recentRuns()
    val editInConsole: (() -> Unit)? =
        onEditInConsole
            ?: serverUrl?.let { url ->
                { openConsoleInBrowser(context, consoleUrl(url)) }
            }

    PullToRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = onRefresh,
        modifier = modifier.fillMaxSize(),
    ) {
        Column(
            modifier =
                Modifier
                    .fillMaxSize()
                    .verticalScroll(rememberScrollState())
                    .padding(16.dp)
                    .testTag("automation_detail_screen"),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.Top,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = automation.title.ifBlank { "Untitled automation" },
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.weight(1f),
                )
                StatePill(label = status.label, tone = status.tone, modifier = Modifier.testTag("automation_detail_status"))
            }
            if (state.error != null) {
                Row(
                    modifier = Modifier.fillMaxWidth().testTag("automation_detail_inline_error"),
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
                    modifier = Modifier.testTag("automation_notice"),
                )
            }
            if (state.actionError != null) {
                Text(
                    text = state.actionError,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.testTag("automation_action_error"),
                )
            }

            Card(modifier = Modifier.fillMaxWidth()) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = "What it does",
                        style = MaterialTheme.typography.titleSmall,
                    )
                    Text(
                        text = plainSummary(automation),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    if (!automation.instruction.isNullOrBlank()) {
                        Text(
                            text = automation.instruction,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        BeeAvatar(
                            name = automation.beeId,
                            avatarUrl = null,
                            accent = null,
                            serverOrigin = origin,
                            size = 32.dp,
                        )
                        Text(
                            text = "Bee: ${automation.beeId.ifBlank { "No bee" }}",
                            style = MaterialTheme.typography.bodyMedium,
                        )
                    }
                    Text(
                        text = "When: ${triggerWords(automation.trigger)}",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.testTag("automation_trigger_summary"),
                    )
                    if (automation.nextRunAt != null && !paused) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            Text(
                                text = "Next run:",
                                style = MaterialTheme.typography.bodyMedium,
                            )
                            RelativeTime(timestamp = automation.nextRunAt)
                        }
                    }
                    Text(
                        text = "Tools: ${if (automation.tools.isEmpty()) "None" else automation.tools.joinToString(", ")}",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Text(
                        text = "Revision ${automation.rev}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Button(
                    onClick = { pendingAction = AutomationAction.RunNow },
                    enabled = !paused && !busy,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("automation_run_now"),
                ) {
                    Text("Run now")
                }
                if (paused) {
                    Button(
                        onClick = { pendingAction = AutomationAction.Resume },
                        enabled = !busy,
                        modifier = Modifier.heightIn(min = 48.dp).testTag("automation_resume"),
                    ) {
                        Text("Resume")
                    }
                } else {
                    Button(
                        onClick = { pendingAction = AutomationAction.Pause },
                        enabled = !busy,
                        modifier = Modifier.heightIn(min = 48.dp).testTag("automation_pause"),
                    ) {
                        Text("Pause")
                    }
                }
                if (busy) {
                    Text(
                        text = "Working…",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            if (paused) {
                Text(
                    text = "Resume it first to run it now.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (editInConsole != null) {
                OutlinedButton(
                    onClick = editInConsole,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("automation_edit_console"),
                ) {
                    Text("Edit in console")
                }
            }

            Text(
                text = "Recent runs",
                style = MaterialTheme.typography.titleMedium,
            )
            if (state.runsError != null) {
                Row(
                    modifier = Modifier.fillMaxWidth().testTag("automation_runs_error"),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text(
                        text = state.runsError,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.weight(1f),
                    )
                    TextButton(
                        onClick = onRetryRuns,
                        modifier = Modifier.testTag("automation_runs_retry"),
                    ) {
                        Text("Retry")
                    }
                }
            }
            when {
                runs.isEmpty() && state.runsLoading -> {
                    Text(
                        text = "Loading runs…",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("automation_runs_loading"),
                    )
                }
                runs.isEmpty() -> {
                    Text(
                        text = "It hasn't run yet.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("automation_runs_empty"),
                    )
                }
                else -> {
                    runs.forEach { run ->
                        AutomationRunRow(run = run, onClick = { onRunClick(run.id) })
                    }
                    if (state.runsLoading) {
                        Text(
                            text = "Loading runs…",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.testTag("automation_runs_loading"),
                        )
                    }
                    if (state.runsMore) {
                        TextButton(
                            onClick = onLoadMoreRuns,
                            enabled = !state.runsLoading,
                            modifier = Modifier.testTag("automation_runs_more"),
                        ) {
                            Text("Older runs")
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AutomationRunRow(
    run: AutomationRunDto,
    onClick: () -> Unit,
) {
    val outcome = runOutcomeDisplay(run.outcome)
    Card(
        modifier =
            Modifier
                .fillMaxWidth()
                .clickable(onClick = onClick)
                .testTag("automation_run_${run.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                StatePill(label = outcome.label, tone = outcome.tone)
                Text(
                    text = run.summary?.takeIf { it.isNotBlank() } ?: run.error?.takeIf { it.isNotBlank() } ?: "No summary",
                    style = MaterialTheme.typography.bodyMedium,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (run.startedAt.isNotBlank()) {
                    RelativeTime(timestamp = run.startedAt)
                }
                val duration = durationLabel(run.durationMs)
                if (duration.isNotEmpty()) {
                    Text(
                        text = duration,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (run.triggerKind.isNotBlank() && run.triggerKind != "schedule") {
                    Text(
                        text = run.triggerKind,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

private data class ConfirmCopy(
    val title: String,
    val message: String,
    val confirmLabel: String,
    val tone: ConfirmTone,
)

private fun confirmCopy(action: AutomationAction): ConfirmCopy =
    when (action) {
        AutomationAction.RunNow ->
            ConfirmCopy(
                title = "Run this automation now?",
                message = "It will start a run right away and may notify you when it finishes.",
                confirmLabel = "Start run",
                tone = ConfirmTone.Outward,
            )
        AutomationAction.Pause ->
            ConfirmCopy(
                title = "Pause this automation?",
                message = "It won't run again until you resume it.",
                confirmLabel = "Pause it",
                tone = ConfirmTone.Destructive,
            )
        AutomationAction.Resume ->
            ConfirmCopy(
                title = "Resume this automation?",
                message = "It will run on its schedule again.",
                confirmLabel = "Resume it",
                tone = ConfirmTone.Outward,
            )
    }

@Preview(showBackground = true)
@Composable
private fun AutomationDetailScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        AutomationDetailScreen(
            state =
                AutomationDetailUiState(
                    ref = "11",
                    loading = false,
                    automation =
                        AutomationDto(
                            id = 11,
                            title = "Release watch",
                            beeId = "scout",
                            status = "active",
                            rev = 2,
                            instruction = "Check releases and report changes.",
                            trigger = AutomationTriggerDto(type = "schedule", rrule = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"),
                            runs = null,
                        ),
                    runs =
                        listOf(
                            AutomationRunDto(
                                id = 501,
                                outcome = "success",
                                summary = "Found v2.1.",
                                startedAt = "2026-12-16T17:05:00Z",
                            ),
                        ),
                    runsPaged = true,
                ),
            onRetry = {},
            onRefresh = {},
            onAction = {},
            onRunClick = {},
            onLoadMoreRuns = {},
            onRetryRuns = {},
        )
    }
}
