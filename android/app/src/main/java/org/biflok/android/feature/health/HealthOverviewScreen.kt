package org.biflok.android.feature.health

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.relativeTime

internal fun healthNumber(value: Double): String = value.toString().let { if (it.endsWith(".0")) it.dropLast(2) else it }

@Composable
fun HealthOverviewScreen(
    state: HealthOverviewUiState,
    onRefresh: () -> Unit = {},
    onRetry: () -> Unit = onRefresh,
    onOpenChat: () -> Unit = {},
    onOpenConsole: () -> Unit = {},
    onOpenEntries: () -> Unit = {},
    onOpenData: () -> Unit = {},
    onOpenRoutines: () -> Unit = {},
    onSetDryRun: (Boolean) -> Unit = {},
    onRunRoutine: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val t = MaterialTheme.typography
    val c = MaterialTheme.colorScheme
    when {
        state.loading && state.overview == null -> LoadingList(modifier = modifier.testTag("health_overview_loading"), rows = 4)
        state.error != null && state.overview == null ->
            ErrorState(message = state.error, onRetry = onRetry, modifier = modifier.testTag("health_overview_error"))
        else ->
            Column(
                modifier =
                    modifier
                        .fillMaxSize()
                        .verticalScroll(rememberScrollState())
                        .padding(16.dp)
                        .testTag("health_overview"),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Row(Modifier.fillMaxWidth()) {
                    Column(Modifier.weight(1f)) {
                        Text("Health", style = t.headlineMedium)
                    }
                    TextButton(onClick = onRefresh, modifier = Modifier.testTag("health_refresh")) { Text("Refresh") }
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    TextButton(onClick = onOpenEntries, modifier = Modifier.testTag("health_open_entries")) { Text("Entries") }
                    TextButton(onClick = onOpenData, modifier = Modifier.testTag("health_open_data")) { Text("My data") }
                    TextButton(onClick = onOpenRoutines, modifier = Modifier.testTag("health_open_routines")) { Text("Routines") }
                }
                HiveCard(Modifier.testTag("health_chat_card")) {
                    Text("Chat with Hale", style = t.titleMedium)
                    Text("Ask about your day, or log a meal, weight or symptom.", style = t.bodyMedium)
                    Button(onClick = onOpenChat, modifier = Modifier.testTag("health_open_chat")) { Text("Open chat") }
                }
                state.error?.let { Text(it, style = t.bodySmall, color = c.error, modifier = Modifier.testTag("health_error")) }
                val overview = state.overview
                if (overview == null) {
                    Text("Nothing here yet.", modifier = Modifier.testTag("health_overview_empty"))
                    return@Column
                }
                HiveCard(Modifier.testTag("health_today")) {
                    Text("Today", style = t.titleMedium)
                    val today = overview.today
                    Text(
                        "Weight: ${today.weight?.let { "${healthNumber(it)} kg" } ?: "Not measured"}",
                        style = t.bodyMedium,
                        modifier = Modifier.testTag("health_weight"),
                    )
                    val target = today.kcalTarget?.let(::healthNumber) ?: "—"
                    val kcal = today.kcalIn?.let { "${healthNumber(it)} / $target kcal" } ?: "Not measured"
                    Text("Calories: $kcal", style = t.bodyMedium, modifier = Modifier.testTag("health_kcal"))
                    Text(
                        "Protein: ${today.protein?.let { "${healthNumber(it)} g" } ?: "Not measured"}",
                        style = t.bodyMedium,
                        modifier = Modifier.testTag("health_protein"),
                    )
                    Text(
                        "Steps: ${today.steps?.let(::healthNumber) ?: "Not measured"}",
                        style = t.bodyMedium,
                        modifier = Modifier.testTag("health_steps"),
                    )
                    Text(
                        "Sleep score: ${today.sleepScore?.let(::healthNumber) ?: "Not measured"}",
                        style = t.bodyMedium,
                        modifier = Modifier.testTag("health_sleep"),
                    )
                }
                if (overview.connection.isNotEmpty()) {
                    val summary =
                        overview.connection.toSortedMap().entries.joinToString(" · ") {
                            "${healthLabel(it.key)}: ${if (it.value) "Connected" else "Not connected"}"
                        }
                    Row(Modifier.fillMaxWidth().testTag("health_connections")) {
                        Text(summary, style = t.bodySmall, modifier = Modifier.weight(1f).testTag("health_connections_summary"))
                        TextButton(onClick = onOpenConsole, modifier = Modifier.testTag("health_manage_web")) { Text("Manage") }
                    }
                }
                HiveCard(Modifier.testTag("health_track_guard")) {
                    Text("Track guard", style = t.titleMedium)
                    if (overview.trackGuard.isEmpty()) Text("No Track guard findings.", style = t.bodySmall)
                    overview.trackGuard.forEach { finding ->
                        var open by remember(finding.id) { mutableStateOf(false) }
                        TextButton(onClick = { open = !open }, modifier = Modifier.testTag("health_finding_toggle_${finding.id}")) {
                            Text("${healthLabel(finding.id)} · severity ${finding.severity}")
                        }
                        if (open) {
                            val text =
                                finding.evidence.entries
                                    .joinToString(
                                        "\n",
                                    ) { "${healthLabel(it.key)}: ${it.value}" }
                                    .ifEmpty { "No evidence recorded." }
                            Text(text, style = t.bodySmall, modifier = Modifier.testTag("health_finding_evidence_${finding.id}"))
                        }
                    }
                }
                HiveCard(Modifier.testTag("health_goals")) {
                    Text("Goals", style = t.titleMedium)
                    overview.goals.forEach { goal ->
                        Text("${goal.title}: ${goal.progressPct?.let { "${healthNumber(it)}%" } ?: "—"}", style = t.bodyMedium)
                    }
                }
                HiveCard(Modifier.testTag("health_routines")) {
                    Row(Modifier.fillMaxWidth()) {
                        Text("Routines", style = t.titleMedium, modifier = Modifier.weight(1f))
                        Text("Dry run", style = t.labelMedium)
                        Switch(
                            checked = state.dryRun,
                            onCheckedChange = onSetDryRun,
                            enabled = state.running == null,
                            modifier = Modifier.testTag("health_dry_run"),
                        )
                    }
                    state.runMessage?.let { Text(it, style = t.bodySmall, modifier = Modifier.testTag("health_run_result")) }
                    overview.routines.forEach { row ->
                        val full = state.routines[row.routine]
                        Column(
                            Modifier.fillMaxWidth().testTag("health_routine_${row.routine}"),
                            verticalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            val status = if (!row.enabled) "Disabled" else row.lastStatus?.let(::healthLabel) ?: "Not run"
                            Text("${healthLabel(row.routine)} · $status", style = t.bodyMedium)
                            val last = full?.lastRunAt?.let(::relativeTime) ?: "never"
                            Text("Last run: $last · Next: ${row.nextDue?.let(::relativeTime) ?: "—"}", style = t.bodySmall)
                            Button(
                                onClick = { onRunRoutine(row.routine) },
                                enabled = state.running == null,
                                modifier = Modifier.testTag("health_run_${row.routine}"),
                            ) {
                                Text(if (state.running == row.routine) "Running…" else "Run now")
                            }
                        }
                    }
                }
                HiveCard(Modifier.testTag("health_messages")) {
                    Text("From Hale", style = t.titleMedium)
                    if (state.messages.isEmpty()) Text("No messages from Hale yet.", style = t.bodySmall)
                    state.messages.take(5).forEach { turn ->
                        Column(Modifier.fillMaxWidth().testTag("health_message"), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(turn.text, style = t.bodyMedium)
                        }
                    }
                }
            }
    }
}
