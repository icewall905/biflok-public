package org.biflok.android.feature.turns

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.absoluteTime
import org.biflok.android.core.ui.theme.BiflokTheme

data class TurnDetailActions(
    val onRetry: () -> Unit = {},
    val onCommentChange: (String) -> Unit = {},
    val onMark: () -> Unit = {},
    val onUnmark: () -> Unit = {},
    val onLabel: (TurnLabel) -> Unit = {},
    val onExplain: () -> Unit = {},
)

/** One turn: what was said, its follow-up mark, an explanation on request, and how it ran. */
@Composable
fun TurnDetailScreen(
    state: TurnDetailUiState,
    actions: TurnDetailActions,
    modifier: Modifier = Modifier,
) {
    val turn = state.turn
    when {
        turn == null && state.error != null ->
            ErrorState(
                message = state.error,
                onRetry = actions.onRetry,
                modifier = modifier.testTag("turn_error"),
            )
        turn == null -> LoadingList(modifier = modifier.testTag("turn_loading"), rows = 4)
        else ->
            Column(
                modifier =
                    modifier
                        .fillMaxSize()
                        .imePadding()
                        .verticalScroll(rememberScrollState())
                        .padding(16.dp)
                        .testTag("turn_screen"),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Header(turn)
                Conversation(turn)
                if (turn.voice == true || turn.label != null) LabelCard(turn, state, actions)
                FollowupCard(turn, state, actions)
                ExplainCard(state, actions)
                NoiseGateCard(turn)
                StepsCard(turn)
                TechnicalCard(turn)
            }
    }
}

@Composable
private fun Header(turn: TurnDetailDto) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        SelectionContainer(modifier = Modifier.weight(1f)) {
            Text(text = "Turn #${turn.id}", style = MaterialTheme.typography.headlineMedium)
        }
        if (turn.followup != null) StatePill(label = "Marked", tone = StatePillTone.Waiting)
        turnStatus(turn.outcome, turn.silent)?.let { StatePill(label = it.label, tone = it.tone) }
    }
    Helper(
        listOfNotNull(turnSourceLabel(turn.source), absoluteTime(turn.createdAt), turn.durationMs?.let(::tookText))
            .joinToString(" · "),
    )
}

@Composable
private fun Section(
    title: String,
    tag: String,
    content: @Composable ColumnScope.() -> Unit,
) {
    Card(modifier = Modifier.fillMaxWidth().testTag(tag)) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                text = title,
                style = MaterialTheme.typography.titleMedium,
                modifier = Modifier.semantics { heading() },
            )
            content()
        }
    }
}

@Composable
private fun Helper(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun Problem(text: String?) {
    if (text != null) Text(text = text, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium)
}

@Composable
private fun Conversation(turn: TurnDetailDto) {
    val input =
        turn.messages
            ?.input
            ?.trim()
            .orEmpty()
    val output =
        turn.messages
            ?.output
            ?.trim()
            .orEmpty()
    val progress = turn.messages?.progress.orEmpty()
    Section(title = "What was said", tag = "turn_conversation") {
        SelectionContainer {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = input.ifEmpty { "No message saved for this turn." },
                    style = MaterialTheme.typography.titleSmall,
                )
                progress.forEach { Helper("• $it") }
                Text(text = output.ifEmpty { "No reply." }, style = MaterialTheme.typography.bodyLarge)
            }
        }
    }
}

@Composable
private fun LabelCard(
    turn: TurnDetailDto,
    state: TurnDetailUiState,
    actions: TurnDetailActions,
) {
    Section(title = "Was this for Mycroft?", tag = "turn_label") {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TurnLabel.entries.forEach { label ->
                FilterChip(
                    selected = turn.label == label.param,
                    onClick = { actions.onLabel(label) },
                    enabled = !state.labelling,
                    label = { Text(label.words) },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("turn_label_${label.param}"),
                )
            }
        }
        Problem(state.labelError)
    }
}

@Composable
private fun FollowupCard(
    turn: TurnDetailDto,
    state: TurnDetailUiState,
    actions: TurnDetailActions,
) {
    val followup = turn.followup
    Section(title = "Follow-up", tag = "turn_followup") {
        Helper(
            if (followup == null) {
                "Mark this turn so it can be found and investigated later."
            } else {
                "Marked by ${followup.createdBy}, ${absoluteTime(followup.createdAt)}."
            },
        )
        OutlinedTextField(
            value = state.comment,
            onValueChange = actions.onCommentChange,
            label = { Text("Comment (optional)") },
            placeholder = { Text("What looks wrong with this turn?") },
            enabled = !state.saving,
            minLines = 2,
            modifier = Modifier.fillMaxWidth().testTag("turn_comment"),
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(
                onClick = actions.onMark,
                enabled = !state.saving,
                modifier = Modifier.heightIn(min = 48.dp).testTag("turn_mark"),
            ) {
                Text(
                    when {
                        state.saving -> "Saving…"
                        followup != null -> "Save comment"
                        else -> "Mark for follow-up"
                    },
                )
            }
            if (followup != null) {
                TextButton(
                    onClick = actions.onUnmark,
                    enabled = !state.saving,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("turn_unmark"),
                ) { Text("Remove mark") }
            }
        }
        state.followupNote?.let { Helper(it) }
        Problem(state.followupError)
    }
}

@Composable
private fun ExplainCard(
    state: TurnDetailUiState,
    actions: TurnDetailActions,
) {
    val explanation = state.explanation
    Section(title = "What happened?", tag = "turn_explain") {
        if (explanation == null) {
            Helper("Sends this turn's saved log to the configured model, which explains it in plain language.")
        } else {
            SelectionContainer { Text(text = explanation.explanation, style = MaterialTheme.typography.bodyMedium) }
            Helper("Explained by ${explanation.model}")
        }
        Button(
            onClick = actions.onExplain,
            enabled = !state.explaining,
            modifier = Modifier.heightIn(min = 48.dp).testTag("turn_explain_button"),
        ) {
            Text(
                when {
                    state.explaining -> "Reading the log…"
                    explanation != null -> "Ask again"
                    else -> "Explain this turn"
                },
            )
        }
        Problem(state.explainError)
    }
}

@Composable
private fun NoiseGateCard(turn: TurnDetailDto) {
    val facts = remember(turn) { noiseGateFacts(turn) }
    if (facts.isEmpty()) return
    Section(title = if (turn.silent == true) "Why it stayed quiet" else "Why it answered", tag = "turn_gate") {
        facts.forEach { (term, value) ->
            Column {
                Helper(term)
                Text(text = value, style = MaterialTheme.typography.bodyMedium)
            }
        }
    }
}

@Composable
private fun StepsCard(turn: TurnDetailDto) {
    val steps = turn.spans.filter { it.stage != "turn" }
    if (steps.isEmpty()) return
    val total = maxOf(turn.durationMs ?: 0.0, steps.maxOf { it.offsetMs + it.durationMs }, 1.0)
    Section(title = "Steps", tag = "turn_steps") {
        steps.forEach { step -> Step(step, total) }
    }
}

/** A step's name and time, over a bar that shows when in the turn it ran. */
@Composable
private fun Step(
    step: TurnSpan,
    total: Double,
) {
    val failed = spanFailed(step)
    val color = if (failed) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                text = stageLabel(step.stage) + if (failed) " · ${words(step.outcome).lowercase()}" else "",
                style = MaterialTheme.typography.bodyMedium,
                color = if (failed) color else MaterialTheme.colorScheme.onSurface,
                modifier = Modifier.weight(1f),
            )
            Text(text = tookText(step.durationMs), style = MaterialTheme.typography.labelMedium)
        }
        Row(modifier = Modifier.fillMaxWidth()) {
            val before = share(step.offsetMs, total)
            val width = share(step.durationMs, total)
            Spacer(modifier = Modifier.weight(before))
            Box(modifier = Modifier.weight(width).height(4.dp).background(color, CircleShape))
            Spacer(modifier = Modifier.weight((1f - before - width).coerceAtLeast(MIN_SHARE)))
        }
    }
}

private const val MIN_SHARE = 0.005f

/** A layout weight must be above zero, and a very short step should still be visible. */
private fun share(
    ms: Double,
    total: Double,
): Float = (ms / total).toFloat().coerceIn(MIN_SHARE, 1f)

private val PrettyJson = Json { prettyPrint = true }

@Composable
private fun TechnicalCard(turn: TurnDetailDto) {
    val messages = turn.messages ?: return
    var open by rememberSaveable { mutableStateOf(false) }
    Section(title = "Technical details", tag = "turn_technical") {
        TextButton(onClick = { open = !open }, modifier = Modifier.heightIn(min = 48.dp).testTag("turn_technical_toggle")) {
            Text(if (open) "Hide" else "Show")
        }
        if (open) {
            Raw("Request context", messages.context)
            Raw("Configured models", messages.models)
            messages.diagnostics.forEach { Raw("Diagnostic", it) }
        }
    }
}

@Composable
private fun Raw(
    title: String,
    value: JsonElement?,
) {
    if (value == null) return
    val text = remember(value) { PrettyJson.encodeToString(JsonElement.serializer(), value) }
    Helper(title)
    SelectionContainer {
        Text(text = text, style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace)
    }
}

@Preview(showBackground = true, heightDp = 1200)
@Composable
private fun TurnDetailScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        TurnDetailScreen(
            state =
                TurnDetailUiState(
                    loading = false,
                    turn =
                        TurnDetailDto(
                            id = 1176,
                            createdAt = "2026-12-17T18:08:48Z",
                            source = "desktop",
                            outcome = "ok",
                            durationMs = 14447.0,
                            spans =
                                listOf(
                                    TurnSpan("model.primary", 37.0, 806.0, "ok"),
                                    TurnSpan("tool.desktop.key", 843.0, 1104.0, "read"),
                                ),
                            messages = TurnMessages(input = "Close the browser", output = "The browser is closed."),
                        ),
                ),
            actions = TurnDetailActions(),
        )
    }
}
