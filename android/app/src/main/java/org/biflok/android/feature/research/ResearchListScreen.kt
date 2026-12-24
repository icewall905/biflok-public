package org.biflok.android.feature.research

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.theme.BiflokTheme

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ResearchListScreen(
    state: ResearchListUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onLoadMore: () -> Unit,
    onOpenReport: (Int) -> Unit,
    onCreate: (question: String, depth: String, onCreated: (Int) -> Unit) -> Unit,
    onDismissActionError: () -> Unit,
    modifier: Modifier = Modifier,
    startWithNewSheet: Boolean = false,
) {
    var newSheetOpen by rememberSaveable { mutableStateOf(startWithNewSheet) }

    when {
        state.loading && state.reports.isEmpty() -> {
            LoadingList(modifier = modifier.fillMaxSize().testTag("research_loading"), rows = 4)
        }
        state.error != null && state.reports.isEmpty() -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.fillMaxSize().testTag("research_error"),
                title = "Could not load research",
            )
        }
        else -> {
            PullToRefreshBox(
                isRefreshing = state.refreshing,
                onRefresh = onRefresh,
                modifier = modifier.fillMaxSize().testTag("research_list_screen"),
            ) {
                LazyColumn(
                    modifier = Modifier.fillMaxSize().testTag("research_list"),
                    contentPadding = PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    item(key = "header") {
                        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = "Research",
                                        style = MaterialTheme.typography.headlineMedium,
                                    )
                                    Text(
                                        text =
                                            "Ask a question; the Researcher reads sources, " +
                                                "writes a report and checks every citation.",
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                                Button(
                                    onClick = {
                                        onDismissActionError()
                                        newSheetOpen = true
                                    },
                                    modifier =
                                        Modifier
                                            .padding(start = 8.dp)
                                            .heightIn(min = 48.dp)
                                            .testTag("new_research_button"),
                                ) {
                                    Text("New research")
                                }
                            }
                            if (state.error != null) {
                                Text(
                                    text = state.error,
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.error,
                                    modifier = Modifier.testTag("research_refresh_error"),
                                )
                            }
                            if (state.actionError != null && !newSheetOpen) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text(
                                        text = state.actionError,
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = MaterialTheme.colorScheme.error,
                                        modifier = Modifier.weight(1f).testTag("research_action_error"),
                                    )
                                    TextButton(onClick = onDismissActionError) { Text("Dismiss") }
                                }
                            }
                        }
                    }
                    if (state.reports.isEmpty()) {
                        item(key = "empty") {
                            EmptyState(
                                title = "No reports yet",
                                message = "Ask a question to start your first research report.",
                                actionLabel = "New research",
                                onAction = {
                                    onDismissActionError()
                                    newSheetOpen = true
                                },
                            )
                        }
                    }
                    items(state.reports, key = { "report_${it.id}" }) { report ->
                        ResearchCard(report = report, onClick = { onOpenReport(report.id) })
                    }
                    if (state.more) {
                        item(key = "more") {
                            TextButton(
                                onClick = onLoadMore,
                                enabled = !state.loadingMore,
                                modifier =
                                    Modifier
                                        .fillMaxWidth()
                                        .heightIn(min = 48.dp)
                                        .testTag("load_more_button"),
                            ) {
                                Text(if (state.loadingMore) "Loading…" else "Older reports")
                            }
                        }
                    }
                }
            }
        }
    }

    if (newSheetOpen) {
        NewResearchSheet(
            busy = state.creating,
            error = state.actionError,
            onDismiss = {
                if (!state.creating) {
                    newSheetOpen = false
                    onDismissActionError()
                }
            },
            onSubmit = { question, depth ->
                onCreate(question, depth) { reportId ->
                    newSheetOpen = false
                    onOpenReport(reportId)
                }
            },
        )
    }
}

@Composable
private fun ResearchCard(
    report: ResearchSummaryDto,
    onClick: () -> Unit,
) {
    val status = report.status.ifBlank { "queued" }
    val step = researchStepIndex(status)
    Card(
        onClick = onClick,
        modifier = Modifier.fillMaxWidth().testTag("research_card_${report.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.Top,
            ) {
                Text(
                    text = report.question,
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.weight(1f).testTag("research_question_${report.id}"),
                )
                StatePill(label = status, tone = researchStatusTone(status))
            }
            LinearProgressIndicator(
                progress = { step / 4f },
                modifier =
                    Modifier
                        .fillMaxWidth()
                        .height(6.dp)
                        .testTag("research_progress_${report.id}"),
                trackColor = MaterialTheme.colorScheme.surfaceVariant,
            )
            val sourcesLine =
                report.stats
                    ?.sourcesUsed
                    ?.let { used ->
                        val count = if (used == 1) "1 source" else "$used sources"
                        " · $count"
                    }.orEmpty()
            Text(
                text = "${researchStatusText(status)} · ${report.depth}$sourcesLine",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.testTag("research_summary_${report.id}"),
            )
            if (report.createdAt.isNotBlank()) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.End,
                ) {
                    RelativeTime(timestamp = report.createdAt)
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun ResearchListScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        ResearchListScreen(
            state =
                ResearchListUiState(
                    loading = false,
                    reports =
                        listOf(
                            ResearchSummaryDto(
                                id = 42,
                                question = "Which heat pumps work best in Danish winters?",
                                depth = "normal",
                                status = "done",
                                createdAt = "2026-12-16T14:30:00Z",
                                stats = ResearchStatsDto(sourcesFound = 3, sourcesUsed = 2),
                            ),
                        ),
                ),
            onRefresh = {},
            onRetry = {},
            onLoadMore = {},
            onOpenReport = {},
            onCreate = { _, _, _ -> },
            onDismissActionError = {},
        )
    }
}
