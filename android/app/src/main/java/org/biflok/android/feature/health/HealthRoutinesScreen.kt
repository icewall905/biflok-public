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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.relativeTime

data class HealthRoutineDraft(
    val enabled: Boolean = true,
    val atTime: String = "",
    val weekday: String = "",
    val delivery: String = "notify",
    val config: String = "{}",
)

data class HealthRoutinesUiState(
    val loading: Boolean = true,
    val error: String? = null,
    val routines: List<HealthRoutineDto> = emptyList(),
    val drafts: Map<String, HealthRoutineDraft> = emptyMap(),
    val saving: String? = null,
    val dryRun: Boolean = false,
    val running: String? = null,
    val runResults: Map<String, String> = emptyMap(),
    val notice: String? = null,
    val actionError: String? = null,
)

internal fun routineDraft(row: HealthRoutineDto): HealthRoutineDraft =
    HealthRoutineDraft(row.enabled, row.atTime.orEmpty(), row.weekday?.toString().orEmpty(), row.delivery, row.config.toString())

internal fun routineUpdate(
    draft: HealthRoutineDraft,
    version: Int,
): Pair<HealthRoutineUpdateRequest?, String?> {
    val atTime =
        draft.atTime.trim().takeIf { it.isNotEmpty() }?.let {
            parseHealthTime(it)?.toString()
                ?: return null to "Time must be HH:MM."
        }
    val weekday =
        draft.weekday.trim().takeIf { it.isNotEmpty() }?.let {
            it.toIntOrNull()?.takeIf { day -> day in 0..6 }
                ?: return null to "Weekday must be 0 (Monday) to 6 (Sunday)."
        }
    if (draft.delivery !in listOf("notify", "inbox", "silent")) return null to "Delivery must be notify, inbox or silent."
    val config = parseHealthConfig(draft.config) ?: return null to "Config must be a JSON object."
    return HealthRoutineUpdateRequest(version, draft.enabled, atTime, weekday, config, draft.delivery) to null
}

class HealthRoutinesViewModel(
    private val repository: HealthRepository,
) : ViewModel() {
    private val _uiState = MutableStateFlow(HealthRoutinesUiState())
    val uiState: StateFlow<HealthRoutinesUiState> = _uiState.asStateFlow()

    init {
        load()
    }

    fun retry() = load()

    fun refresh() = load()

    private fun load(keepDrafts: Boolean = false) {
        if (!keepDrafts) _uiState.update { it.copy(loading = true, error = null) }
        viewModelScope.launch {
            when (val result = repository.routines()) {
                is Outcome.Err -> _uiState.update { it.copy(loading = false, error = result.error.displayMessage) }
                is Outcome.Ok -> {
                    val next =
                        if (keepDrafts) {
                            _uiState.value.routines.associate { it.routine to it.nextDue }
                        } else {
                            (repository.overview() as? Outcome.Ok)
                                ?.value
                                ?.routines
                                .orEmpty()
                                .associate { it.routine to it.nextDue }
                        }
                    val rows = result.value.map { row -> row.copy(nextDue = row.nextDue ?: next[row.routine]) }
                    _uiState.update { s ->
                        val drafts =
                            if (keepDrafts) {
                                rows.associate { it.routine to (s.drafts[it.routine] ?: routineDraft(it)) }
                            } else {
                                rows.associate {
                                    it.routine to
                                        routineDraft(it)
                                }
                            }
                        s.copy(loading = false, error = null, routines = rows, drafts = drafts)
                    }
                }
            }
        }
    }

    fun setDryRun(dryRun: Boolean) = _uiState.update { it.copy(dryRun = dryRun) }

    fun onDraftChange(
        routine: String,
        draft: HealthRoutineDraft,
    ) = _uiState.update { it.copy(drafts = it.drafts + (routine to draft), actionError = null, notice = null) }

    fun save(routine: String) {
        val state = _uiState.value
        val row = state.routines.firstOrNull { it.routine == routine } ?: return
        val draft = state.drafts[routine] ?: return
        if (state.saving != null) return
        val (body, error) = routineUpdate(draft, row.version)
        if (body == null) {
            _uiState.update { it.copy(actionError = error) }
            return
        }
        _uiState.update { it.copy(saving = routine, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val result = repository.updateRoutine(routine, body)) {
                is Outcome.Ok ->
                    _uiState.update { s ->
                        val saved = result.value.copy(nextDue = result.value.nextDue ?: row.nextDue)
                        s.copy(
                            saving = null,
                            routines = s.routines.map { if (it.routine == routine) saved else it },
                            drafts = s.drafts + (routine to routineDraft(saved)),
                            notice = "${healthLabel(routine)} saved.",
                        )
                    }
                is Outcome.Err ->
                    if (result.error is ApiError.Conflict) {
                        _uiState.update { it.copy(saving = null, actionError = "Version conflict — reloaded; review and save again.") }
                        load(keepDrafts = true)
                    } else {
                        _uiState.update { it.copy(saving = null, actionError = result.error.displayMessage) }
                    }
            }
        }
    }

    fun run(routine: String) {
        val state = _uiState.value
        if (state.running != null) return
        val dryRun = state.dryRun
        _uiState.update { it.copy(running = routine) }
        viewModelScope.launch {
            val result = repository.runRoutine(routine, dryRun)
            _uiState.update { s ->
                val text =
                    when (result) {
                        is Outcome.Ok -> {
                            val status = result.value.string("status") ?: "ran"
                            val preview = result.value.string("preview_md")?.takeIf { it.isNotBlank() }
                            listOfNotNull("Status: $status", preview).joinToString("\n")
                        }
                        is Outcome.Err -> result.error.displayMessage
                    }
                s.copy(running = null, runResults = s.runResults + (routine to text))
            }
        }
    }

    companion object {
        fun factory(repository: HealthRepository): ViewModelProvider.Factory = HealthVmFactory { HealthRoutinesViewModel(repository) }
    }
}

@Composable
fun HealthRoutinesScreen(
    state: HealthRoutinesUiState,
    onRefresh: () -> Unit = {},
    onRetry: () -> Unit = onRefresh,
    onSetDryRun: (Boolean) -> Unit = {},
    onDraftChange: (String, HealthRoutineDraft) -> Unit = { _, _ -> },
    onSave: (String) -> Unit = {},
    onRun: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val t = MaterialTheme.typography
    val c = MaterialTheme.colorScheme
    when {
        state.loading && state.routines.isEmpty() -> LoadingList(modifier = modifier.testTag("health_routines_loading"), rows = 4)
        state.error != null && state.routines.isEmpty() ->
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.testTag("health_routines_error"),
            )
        else ->
            Column(
                modifier =
                    modifier
                        .fillMaxSize()
                        .verticalScroll(rememberScrollState())
                        .padding(16.dp)
                        .testTag("health_routines_screen"),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Routines", style = t.headlineMedium)
                    TextButton(onClick = onRefresh, modifier = Modifier.testTag("health_routines_refresh")) { Text("Refresh") }
                }
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Dry run", style = t.labelLarge)
                    Switch(
                        checked = state.dryRun,
                        onCheckedChange = onSetDryRun,
                        enabled = state.running == null,
                        modifier = Modifier.testTag("health_routines_dry_run"),
                    )
                }
                state.error?.let {
                    Text(
                        it,
                        style = t.bodySmall,
                        color = c.error,
                        modifier = Modifier.testTag("health_routines_inline_error"),
                    )
                }
                state.actionError?.let {
                    Text(
                        it,
                        style = t.bodySmall,
                        color = c.error,
                        modifier = Modifier.testTag("health_routines_action_error"),
                    )
                }
                state.notice?.let {
                    Text(
                        it,
                        style = t.bodySmall,
                        color = c.primary,
                        modifier = Modifier.testTag("health_routines_notice"),
                    )
                }
                if (state.routines.isEmpty()) {
                    Text(
                        "No routines yet.",
                        style = t.bodySmall,
                        modifier = Modifier.testTag("health_routines_empty"),
                    )
                }
                state.routines.forEach { row ->
                    val draft = state.drafts[row.routine] ?: routineDraft(row)
                    val status = if (!row.enabled) "Disabled" else row.lastStatus?.let(::healthLabel) ?: "Not run"
                    HiveCard(Modifier.testTag("health_routine_${row.routine}")) {
                        Row(
                            Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text("${healthLabel(row.routine)} · $status", style = t.titleSmall, modifier = Modifier.weight(1f))
                            Switch(
                                checked = draft.enabled,
                                onCheckedChange = { onDraftChange(row.routine, draft.copy(enabled = it)) },
                                enabled = state.saving == null,
                                modifier = Modifier.testTag("health_routine_enabled_${row.routine}"),
                            )
                        }
                        val last = row.lastRunAt?.let(::relativeTime) ?: "never"
                        val next = row.nextDue?.let(::relativeTime) ?: "—"
                        Text("Last run: $last · Next: $next", style = t.bodySmall)
                        row.lastError?.let { Text(it, style = t.bodySmall, color = c.error) }
                        HealthField(
                            "Time (HH:MM)",
                            draft.atTime,
                            { onDraftChange(row.routine, draft.copy(atTime = it)) },
                            "health_routine_time_${row.routine}",
                        )
                        HealthField("Weekday (0 Mon–6 Sun)", draft.weekday, {
                            onDraftChange(row.routine, draft.copy(weekday = it))
                        }, "health_routine_weekday_${row.routine}", KeyboardType.Number)
                        HealthField(
                            "Delivery",
                            draft.delivery,
                            { onDraftChange(row.routine, draft.copy(delivery = it)) },
                            "health_routine_delivery_${row.routine}",
                        )
                        HealthField("Config (JSON)", draft.config, {
                            onDraftChange(row.routine, draft.copy(config = it))
                        }, "health_routine_config_${row.routine}", singleLine = false)
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(onClick = {
                                onSave(row.routine)
                            }, enabled = state.saving == null, modifier = Modifier.testTag("health_routine_save_${row.routine}")) {
                                Text(if (state.saving == row.routine) "Saving…" else "Save")
                            }
                            Button(onClick = {
                                onRun(row.routine)
                            }, enabled = state.running == null, modifier = Modifier.testTag("health_routine_run_${row.routine}")) {
                                Text(if (state.running == row.routine) "Running…" else "Run now")
                            }
                        }
                        state.runResults[row.routine]?.let {
                            Text(
                                it,
                                style = t.bodySmall,
                                modifier = Modifier.testTag("health_routine_result_${row.routine}"),
                            )
                        }
                    }
                }
            }
    }
}
