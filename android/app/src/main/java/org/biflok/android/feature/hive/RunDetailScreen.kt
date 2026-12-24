package org.biflok.android.feature.hive

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.MarkdownText
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.theme.BiflokTheme

@Composable
fun RunDetailScreen(
    state: RunDetailUiState,
    onRetry: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val run = state.run
    when {
        state.loading && run == null -> {
            LoadingList(modifier = modifier.testTag("run_detail_loading"), rows = 4)
            return
        }
        state.error != null && run == null -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.testTag("run_detail_error"),
            )
            return
        }
        run == null -> {
            ErrorState(
                message = "Run not found.",
                onRetry = onRetry,
                modifier = modifier,
            )
            return
        }
    }

    val outcome = runOutcomeDisplay(run.outcome)
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp)
                .testTag("run_detail_screen"),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = "Run ${run.id}",
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.SemiBold,
                )
                val subtitle =
                    listOf(
                        run.automationTitle?.takeIf { it.isNotBlank() },
                        run.beeId.takeIf { it.isNotBlank() }?.let { "Bee $it" },
                    ).filterNotNull().joinToString(" · ")
                if (subtitle.isNotEmpty()) {
                    Text(
                        text = subtitle,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            StatePill(label = outcome.label, tone = outcome.tone)
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(12.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text("Timings", style = MaterialTheme.typography.titleSmall)
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = "Started ",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    if (run.startedAt.isNotBlank()) {
                        RelativeTime(timestamp = run.startedAt)
                    }
                }
                if (run.finishedAt != null) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            text = "Finished ",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        RelativeTime(timestamp = run.finishedAt)
                    }
                }
                val duration = durationLabel(run.durationMs)
                if (duration.isNotEmpty()) {
                    Text(
                        text = "Duration: $duration",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.testTag("run_duration"),
                    )
                }
                val toolCallCount = run.toolCalls ?: run.steps.count { it.kind == "tool" }
                Text(
                    text = "$toolCallCount tool call${if (toolCallCount == 1) "" else "s"}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (run.tokensIn != null || run.tokensOut != null) {
                    Text(
                        text = "${run.tokensIn ?: 0} in / ${run.tokensOut ?: 0} out tokens",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                val flags =
                    listOfNotNull(
                        if (run.changed) "Something changed" else "Nothing new",
                        if (run.delivered) "delivered" else null,
                    ).joinToString(", ")
                Text(
                    text = flags,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }

        if (!run.error.isNullOrBlank()) {
            Text(
                text = "Error: ${run.error}",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.testTag("run_error"),
            )
        }

        Text("Answer", style = MaterialTheme.typography.titleMedium)
        if (!run.summary.isNullOrBlank()) {
            MarkdownText(
                markdown = run.summary,
                modifier = Modifier.fillMaxWidth().testTag("run_answer"),
            )
        } else {
            Text(
                text = "No answer recorded.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.testTag("run_answer_empty"),
            )
        }

        HorizontalDivider()
        Text("Tool calls", style = MaterialTheme.typography.titleMedium)
        val toolSteps = run.steps.filter { it.kind == "tool" }
        if (toolSteps.isEmpty()) {
            Text(
                text = "No tool calls recorded.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.testTag("run_tool_calls_empty"),
            )
        } else {
            toolSteps.forEachIndexed { index, step ->
                RunToolCall(
                    index = index,
                    step = step,
                )
            }
        }
    }
}

@Composable
private fun RunToolCall(
    index: Int,
    step: RunStep,
) {
    var expanded by remember(step.id, index) { mutableStateOf(false) }
    Card(
        modifier =
            Modifier
                .fillMaxWidth()
                .clickable { expanded = !expanded }
                .testTag("run_tool_call_$index"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = step.name?.takeIf { it.isNotBlank() } ?: step.kind.ifBlank { "tool" },
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Medium,
                    modifier = Modifier.weight(1f),
                )
                val failed = step.ok == false
                StatePill(
                    label = if (failed) "Failed" else "OK",
                    tone = if (failed) org.biflok.android.core.ui.StatePillTone.Failed else org.biflok.android.core.ui.StatePillTone.Idle,
                )
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                val duration = durationLabel(step.ms)
                if (duration.isNotEmpty()) {
                    Text(
                        text = duration,
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Text(
                    text = if (expanded) "Hide details" else "Show details",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.primary,
                )
            }
            if (expanded) {
                Text(
                    text = formatStepDetail(step.detail),
                    style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    modifier = Modifier.fillMaxWidth().testTag("run_tool_call_detail_$index"),
                )
            }
        }
    }
}

private val prettyJson = Json { prettyPrint = true }

internal fun formatStepDetail(detail: JsonElement?): String {
    if (detail == null || detail is JsonNull) return "No details recorded."
    return runCatching { prettyJson.encodeToString(JsonElement.serializer(), detail) }.getOrElse { detail.toString() }
}

@Preview(showBackground = true)
@Composable
private fun RunDetailScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        RunDetailScreen(
            state =
                RunDetailUiState(
                    runId = 501,
                    loading = false,
                    run =
                        RunDetail(
                            id = 501,
                            automationTitle = "Release watch",
                            beeId = "scout",
                            startedAt = "2026-12-16T17:05:00Z",
                            finishedAt = "2026-12-16T17:05:04Z",
                            durationMs = 4200.0,
                            outcome = "success",
                            summary = "Found **v2.1**.",
                            toolCalls = 1,
                            steps =
                                listOf(
                                    RunStep(
                                        id = 1,
                                        seq = 1,
                                        kind = "tool",
                                        name = "web_search",
                                        ms = 850.0,
                                        ok = true,
                                        detail = JsonObject(emptyMap()),
                                    ),
                                ),
                        ),
                ),
            onRetry = {},
        )
    }
}
