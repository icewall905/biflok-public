package org.biflok.android.feature.research

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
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
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.nav.openConsoleInBrowser
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.MarkdownText
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.theme.BiflokTheme

private enum class ReportAction {
    Cancel,
    Delete,
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ResearchReportScreen(
    state: ResearchReportUiState,
    onRetry: () -> Unit,
    onCancel: () -> Unit,
    onDelete: () -> Unit,
    modifier: Modifier = Modifier,
    onRefresh: () -> Unit = {},
    onOpenSource: ((String) -> Unit)? = null,
) {
    val context = LocalContext.current
    val openSource: (String) -> Unit =
        onOpenSource ?: { url ->
            if (isWebUrl(url)) openConsoleInBrowser(context, url)
        }
    var pendingAction by remember { mutableStateOf<ReportAction?>(null) }

    val report = state.report
    when {
        state.loading && report == null -> {
            LoadingList(modifier = modifier.fillMaxSize().testTag("report_loading"), rows = 4)
        }
        state.error != null && report == null -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.fillMaxSize().testTag("report_error"),
                title = "Could not load the report",
            )
        }
        report == null -> {
            ErrorState(
                message = "Report not found.",
                onRetry = onRetry,
                modifier = modifier.fillMaxSize().testTag("report_missing"),
            )
        }
        else -> {
            val status = report.status.ifBlank { "queued" }
            val live = isRunningResearchStatus(status)
            val step = researchStepIndex(status)
            val stats = report.stats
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
                            .testTag("report_screen"),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    if (state.refreshing) {
                        LinearProgressIndicator(modifier = Modifier.fillMaxWidth().testTag("report_refreshing"))
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.Top,
                    ) {
                        Text(
                            text = report.question.ifBlank { "Research report" },
                            style = MaterialTheme.typography.headlineSmall,
                            modifier = Modifier.weight(1f).testTag("report_title"),
                        )
                        StatePill(label = status, tone = researchStatusTone(status))
                    }
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        LinearProgressIndicator(
                            progress = { step / 4f },
                            modifier = Modifier.fillMaxWidth().height(6.dp).testTag("report_progress"),
                            trackColor = MaterialTheme.colorScheme.surfaceVariant,
                        )
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                text = researchStatusText(status),
                                style = MaterialTheme.typography.bodyMedium,
                                modifier = Modifier.weight(1f).testTag("report_status_text"),
                            )
                            Text(
                                text = "Depth: ${report.depth}",
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.testTag("report_depth"),
                            )
                        }
                        val sourcesUsed = stats?.sourcesUsed
                        if (sourcesUsed != null) {
                            Text(
                                text = "$sourcesUsed of ${stats?.sourcesFound ?: sourcesUsed} sources used",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        val dropped = stats?.claimsDropped ?: 0
                        if (dropped > 0) {
                            Text(
                                text = "$dropped unsupported claim${if (dropped == 1) "" else "s"} removed",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        if (live) {
                            OutlinedButton(
                                onClick = { pendingAction = ReportAction.Cancel },
                                enabled = !state.acting,
                                modifier = Modifier.heightIn(min = 48.dp).testTag("cancel_report_button"),
                            ) {
                                Text("Cancel")
                            }
                        }
                        OutlinedButton(
                            onClick = { pendingAction = ReportAction.Delete },
                            enabled = !state.acting,
                            colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
                            modifier = Modifier.heightIn(min = 48.dp).testTag("delete_report_button"),
                        ) {
                            Text("Delete")
                        }
                        OutlinedButton(
                            onClick = onRefresh,
                            enabled = !state.refreshing && !state.acting,
                            modifier = Modifier.heightIn(min = 48.dp).testTag("report_refresh_button"),
                        ) {
                            Text("Refresh")
                        }
                    }
                    if (state.error != null) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                text = state.error,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.error,
                                modifier = Modifier.weight(1f).testTag("report_refresh_error"),
                            )
                            TextButton(
                                onClick = onRetry,
                                enabled = !state.refreshing && !state.acting,
                                modifier = Modifier.heightIn(min = 48.dp).testTag("report_retry_button"),
                            ) {
                                Text("Retry")
                            }
                        }
                    }
                    if (state.actionError != null) {
                        Text(
                            text = state.actionError,
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodyMedium,
                            modifier = Modifier.testTag("report_action_error"),
                        )
                    }
                    if (normalizeResearchStatus(status) == "failed") {
                        Text(
                            text = report.error?.takeIf { it.isNotBlank() } ?: "The research didn't find enough to go on.",
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodyMedium,
                            modifier = Modifier.testTag("report_failed_message"),
                        )
                    }
                    val summary = report.summary
                    if (!summary.isNullOrBlank()) {
                        Card(modifier = Modifier.fillMaxWidth().testTag("report_summary_card")) {
                            Text(
                                text = summary,
                                style = MaterialTheme.typography.bodyLarge,
                                modifier = Modifier.padding(14.dp),
                            )
                        }
                    }
                    val body = report.body
                    if (!body.isNullOrBlank()) {
                        Card(modifier = Modifier.fillMaxWidth().testTag("report_body_card")) {
                            MarkdownText(
                                markdown = body,
                                modifier = Modifier.fillMaxWidth().padding(14.dp).testTag("report_body"),
                            )
                        }
                    } else if (live) {
                        Text(
                            text = "The report appears here when it's written.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.testTag("report_pending_body"),
                        )
                    }
                    if (state.sources.isNotEmpty()) {
                        Card(modifier = Modifier.fillMaxWidth().testTag("report_sources_card")) {
                            Column(
                                modifier = Modifier.fillMaxWidth().padding(14.dp),
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                Text(
                                    text = "Sources (${state.sources.size})",
                                    style = MaterialTheme.typography.titleMedium,
                                )
                                state.sources.sortedBy { it.n }.forEach { source ->
                                    SourceRow(source = source, onOpenSource = openSource)
                                }
                            }
                        }
                    }
                    if (report.createdAt.isNotBlank()) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.End,
                        ) {
                            Text(
                                text = "Started ",
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            RelativeTime(timestamp = report.createdAt)
                        }
                    }
                }
            }
        }
    }

    when (pendingAction) {
        ReportAction.Delete -> {
            ConfirmDialog(
                title = "Delete this report?",
                message = "The report and its sources will be deleted. This cannot be undone.",
                confirmLabel = "Delete report",
                dismissLabel = "Keep report",
                tone = ConfirmTone.Destructive,
                onConfirm = {
                    pendingAction = null
                    onDelete()
                },
                onDismiss = { pendingAction = null },
            )
        }
        ReportAction.Cancel -> {
            ConfirmDialog(
                title = "Cancel this research?",
                message = "The Researcher will stop and keep what it has found so far.",
                confirmLabel = "Cancel research",
                dismissLabel = "Keep running",
                tone = ConfirmTone.Destructive,
                onConfirm = {
                    pendingAction = null
                    onCancel()
                },
                onDismiss = { pendingAction = null },
            )
        }
        null -> Unit
    }
}

@Composable
private fun SourceRow(
    source: ResearchSourceDto,
    onOpenSource: (String) -> Unit,
) {
    val openable = isWebUrl(source.url)
    val title = source.title?.trim()?.takeIf { it.isNotBlank() } ?: source.url
    val rowModifier =
        Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .then(if (openable) Modifier.clickable { onOpenSource(source.url) } else Modifier)
            .testTag("source_${source.n}")
    Row(
        modifier = rowModifier,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = "${source.n}.",
            style = MaterialTheme.typography.labelLarge,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = title,
                style = MaterialTheme.typography.bodyMedium,
                color =
                    if (openable) {
                        MaterialTheme.colorScheme.primary
                    } else {
                        MaterialTheme.colorScheme.onSurface
                    },
            )
            Text(
                text = researchSourceHost(source.url),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun ResearchReportScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        ResearchReportScreen(
            state =
                ResearchReportUiState(
                    reportId = 42,
                    loading = false,
                    report =
                        ResearchReportDto(
                            id = 42,
                            question = "Which heat pumps work best in Danish winters?",
                            depth = "normal",
                            status = "done",
                            createdAt = "2026-12-16T14:30:00Z",
                            summary = "Short summary.",
                            body = "## Findings\n\nHeat pumps work well [1].",
                            stats = ResearchStatsDto(sourcesFound = 1, sourcesUsed = 1),
                        ),
                    sources =
                        listOf(
                            ResearchSourceDto(
                                n = 1,
                                url = "https://example.com/heat-pumps",
                                title = "Heat pumps",
                            ),
                        ),
                ),
            onRetry = {},
            onCancel = {},
            onDelete = {},
            onOpenSource = {},
        )
    }
}
