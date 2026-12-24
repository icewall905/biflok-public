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
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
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
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.LoadingList

internal val HealthFactKinds =
    setOf(
        "goal",
        "condition",
        "allergy",
        "intolerance",
        "medication",
        "supplement",
        "injury",
        "lab_result",
        "clinician_advice",
        "preference",
        "note",
    )
internal val HealthSeverities = setOf("low", "medium", "high")
internal val HealthVisibilities = setOf("private", "partner")

data class HealthFactDraft(
    val id: Long? = null,
    val kind: String = "note",
    val title: String = "",
    val detail: String = "",
    val valueNum: String = "",
    val unit: String = "",
    val observedOn: String = "",
    val validUntil: String = "",
    val severity: String = "",
    val visibility: String = "private",
    val version: Int = 1,
)

data class HealthDataUiState(
    val loading: Boolean = true,
    val error: String? = null,
    val facts: List<HealthFactDto> = emptyList(),
    val goals: List<HealthGoalDto> = emptyList(),
    val draft: HealthFactDraft? = null,
    val saving: Boolean = false,
    val draftError: String? = null,
    val actionId: Long? = null,
    val actionError: String? = null,
    val notice: String? = null,
)

private fun List<HealthFactDto>.withFact(fact: HealthFactDto): List<HealthFactDto> = map { if (it.id == fact.id) fact else it }

internal fun factDraft(fact: HealthFactDto): HealthFactDraft =
    HealthFactDraft(
        id = fact.id,
        kind = fact.kind,
        title = fact.title,
        detail = fact.detail,
        valueNum = fact.valueNum?.let(::healthNumber).orEmpty(),
        unit = fact.unit.orEmpty(),
        observedOn = fact.observedOn.orEmpty(),
        validUntil = fact.validUntil.orEmpty(),
        severity = fact.severity.orEmpty(),
        visibility = fact.visibility,
        version = fact.version,
    )

internal fun factBody(draft: HealthFactDraft): Pair<JsonObject?, String?> {
    val create = draft.id == null
    val kind = draft.kind.trim()
    if (create && kind !in HealthFactKinds) return null to "Choose a valid fact kind."
    val title = draft.title.trim()
    if (title.isEmpty() || title.length > 120) return null to "Title must be 1–120 characters."
    val detail = draft.detail.trim()
    if (detail.length > 2000) return null to "Detail must be at most 2000 characters."
    val (value, valueError) = optDouble(draft.valueNum, "Value")
    if (valueError != null) return null to valueError
    val unit = draft.unit.trim()
    if (unit.length > 20) return null to "Unit must be at most 20 characters."
    val (observed, observedError) = optDate(draft.observedOn, "Observed date")
    if (observedError != null) return null to observedError
    val (until, untilError) = optDate(draft.validUntil, "Valid until")
    if (untilError != null) return null to untilError
    if (observed != null && until != null && until < observed) return null to "Valid until must be on or after observed date."
    val severity = draft.severity.trim()
    if (severity.isNotEmpty() && severity !in HealthSeverities) return null to "Severity must be low, medium or high."
    val visibility = draft.visibility.trim()
    if (visibility !in HealthVisibilities) return null to "Visibility must be private or partner."
    val body =
        buildJsonObject {
            if (create) put("kind", kind) else put("version", draft.version)
            put("title", title)
            put("detail", detail)
            put("visibility", visibility)
            value?.let { put("value_num", it) }
            if (unit.isNotEmpty()) put("unit", unit)
            observed?.let { put("observed_on", it.toString()) }
            until?.let { put("valid_until", it.toString()) }
            if (severity.isNotEmpty()) put("severity", severity)
        }
    return body to null
}

class HealthDataViewModel(
    private val repository: HealthRepository,
) : ViewModel() {
    private val _uiState = MutableStateFlow(HealthDataUiState())
    val uiState: StateFlow<HealthDataUiState> = _uiState.asStateFlow()

    init {
        load()
    }

    fun retry() = load()

    fun refresh() = load()

    private fun load() {
        _uiState.update { it.copy(loading = true, error = null) }
        viewModelScope.launch {
            when (val facts = repository.facts()) {
                is Outcome.Err -> _uiState.update { it.copy(loading = false, error = facts.error.displayMessage) }
                is Outcome.Ok -> {
                    val goals = repository.goals()
                    _uiState.update {
                        it.copy(
                            loading = false,
                            facts = facts.value,
                            goals = (goals as? Outcome.Ok)?.value.orEmpty(),
                            error = (goals as? Outcome.Err)?.error?.displayMessage,
                        )
                    }
                }
            }
        }
    }

    fun openCreate() = _uiState.update { it.copy(draft = HealthFactDraft(), draftError = null, notice = null) }

    fun openEdit(fact: HealthFactDto) = _uiState.update { it.copy(draft = factDraft(fact), draftError = null, notice = null) }

    fun closeDraft() = _uiState.update { it.copy(draft = null, draftError = null) }

    fun onDraftChange(draft: HealthFactDraft) = _uiState.update { it.copy(draft = draft, draftError = null) }

    fun saveDraft() {
        val state = _uiState.value
        val draft = state.draft ?: return
        if (state.saving) return
        val (body, error) = factBody(draft)
        if (body == null) {
            _uiState.update { it.copy(draftError = error) }
            return
        }
        _uiState.update { it.copy(saving = true, draftError = null, notice = null) }
        viewModelScope.launch {
            val result = if (draft.id == null) repository.createFact(body) else repository.updateFact(draft.id, body)
            when (result) {
                is Outcome.Ok ->
                    _uiState.update { s ->
                        val rows = if (draft.id == null) s.facts + result.value else s.facts.withFact(result.value)
                        s.copy(saving = false, draft = null, facts = rows, notice = "Fact saved.")
                    }
                is Outcome.Err ->
                    if (result.error is ApiError.Conflict && draft.id != null) {
                        val refreshed = repository.facts()
                        _uiState.update { s ->
                            val rows = (refreshed as? Outcome.Ok)?.value ?: s.facts
                            val latest = rows.firstOrNull { it.id == draft.id }
                            s.copy(
                                saving = false,
                                facts = rows,
                                draft = s.draft?.copy(version = latest?.version ?: s.draft.version),
                                draftError = "Version conflict — reloaded the latest fact; save again.",
                            )
                        }
                    } else {
                        _uiState.update { it.copy(saving = false, draftError = result.error.displayMessage) }
                    }
            }
        }
    }

    fun deleteFact(fact: HealthFactDto) {
        if (_uiState.value.actionId != null) return
        _uiState.update { it.copy(actionId = fact.id, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val result = repository.deleteFact(fact.id)) {
                is Outcome.Ok ->
                    _uiState.update {
                        it.copy(
                            actionId = null,
                            facts =
                                it.facts.filterNot { row ->
                                    row.id == fact.id
                                },
                            notice = "Fact deleted.",
                        )
                    }
                is Outcome.Err -> _uiState.update { it.copy(actionId = null, actionError = result.error.displayMessage) }
            }
        }
    }

    fun confirmFact(fact: HealthFactDto) {
        if (_uiState.value.actionId != null) return
        _uiState.update { it.copy(actionId = fact.id, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val result = repository.confirmFact(fact.id)) {
                is Outcome.Ok ->
                    _uiState.update {
                        it.copy(
                            actionId = null,
                            facts = it.facts.withFact(result.value),
                            notice = "Fact confirmed.",
                        )
                    }
                is Outcome.Err -> _uiState.update { it.copy(actionId = null, actionError = result.error.displayMessage) }
            }
        }
    }

    companion object {
        fun factory(repository: HealthRepository): ViewModelProvider.Factory = HealthVmFactory { HealthDataViewModel(repository) }
    }
}

@Composable
fun HealthDataScreen(
    state: HealthDataUiState,
    onRetry: () -> Unit = {},
    onRefresh: () -> Unit = onRetry,
    onAdd: () -> Unit = {},
    onEdit: (HealthFactDto) -> Unit = {},
    onDraftChange: (HealthFactDraft) -> Unit = {},
    onSave: () -> Unit = {},
    onCancel: () -> Unit = {},
    onDelete: (HealthFactDto) -> Unit = {},
    onConfirm: (HealthFactDto) -> Unit = {},
    onOpenConsole: () -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val t = MaterialTheme.typography
    val c = MaterialTheme.colorScheme
    var pendingDelete by remember { mutableStateOf<HealthFactDto?>(null) }
    pendingDelete?.let { fact ->
        ConfirmDialog(
            title = "Delete this fact?",
            message = fact.title,
            confirmLabel = "Delete",
            tone = ConfirmTone.Destructive,
            onConfirm = {
                pendingDelete = null
                onDelete(fact)
            },
            onDismiss = { pendingDelete = null },
        )
    }
    when {
        state.loading && state.facts.isEmpty() && state.goals.isEmpty() ->
            LoadingList(modifier = modifier.testTag("health_data_loading"), rows = 4)
        state.error != null && state.facts.isEmpty() && state.goals.isEmpty() ->
            ErrorState(message = state.error, onRetry = onRetry, modifier = modifier.testTag("health_data_error"))
        else ->
            Column(
                modifier =
                    modifier
                        .fillMaxSize()
                        .verticalScroll(rememberScrollState())
                        .padding(16.dp)
                        .testTag("health_data_screen"),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text("My data", style = t.headlineMedium)
                    TextButton(onClick = onRefresh, modifier = Modifier.testTag("health_data_refresh")) { Text("Refresh") }
                }
                state.error?.let { Text(it, style = t.bodySmall, color = c.error, modifier = Modifier.testTag("health_data_inline_error")) }
                state.actionError?.let {
                    Text(
                        it,
                        style = t.bodySmall,
                        color = c.error,
                        modifier = Modifier.testTag("health_data_action_error"),
                    )
                }
                state.notice?.let { Text(it, style = t.bodySmall, color = c.primary, modifier = Modifier.testTag("health_data_notice")) }
                state.draft?.let { draft ->
                    HiveCard(Modifier.testTag("health_fact_form")) {
                        Text(if (draft.id == null) "New fact" else "Edit fact", style = t.titleMedium)
                        HealthField("Kind", draft.kind, { onDraftChange(draft.copy(kind = it)) }, "health_fact_kind")
                        HealthField("Title", draft.title, { onDraftChange(draft.copy(title = it)) }, "health_fact_title")
                        HealthField(
                            "Detail",
                            draft.detail,
                            { onDraftChange(draft.copy(detail = it)) },
                            "health_fact_detail",
                            singleLine = false,
                        )
                        HealthField(
                            "Value",
                            draft.valueNum,
                            { onDraftChange(draft.copy(valueNum = it)) },
                            "health_fact_value",
                            KeyboardType.Decimal,
                        )
                        HealthField("Unit", draft.unit, { onDraftChange(draft.copy(unit = it)) }, "health_fact_unit")
                        HealthField(
                            "Observed (YYYY-MM-DD)",
                            draft.observedOn,
                            { onDraftChange(draft.copy(observedOn = it)) },
                            "health_fact_observed",
                        )
                        HealthField(
                            "Valid until (YYYY-MM-DD)",
                            draft.validUntil,
                            { onDraftChange(draft.copy(validUntil = it)) },
                            "health_fact_valid_until",
                        )
                        HealthField(
                            "Severity (low/medium/high)",
                            draft.severity,
                            { onDraftChange(draft.copy(severity = it)) },
                            "health_fact_severity",
                        )
                        HealthField(
                            "Visibility (private/partner)",
                            draft.visibility,
                            { onDraftChange(draft.copy(visibility = it)) },
                            "health_fact_visibility",
                        )
                        state.draftError?.let {
                            Text(
                                it,
                                style = t.bodySmall,
                                color = c.error,
                                modifier = Modifier.testTag("health_fact_error"),
                            )
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(onClick = onSave, enabled = !state.saving, modifier = Modifier.testTag("health_fact_save")) {
                                Text(if (state.saving) "Saving…" else "Save fact")
                            }
                            TextButton(
                                onClick = onCancel,
                                enabled = !state.saving,
                                modifier = Modifier.testTag("health_fact_cancel"),
                            ) { Text("Cancel") }
                        }
                    }
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text("Facts", style = t.titleMedium)
                    TextButton(onClick = onAdd, modifier = Modifier.testTag("health_fact_add")) { Text("Add fact") }
                }
                if (state.facts.isEmpty()) {
                    Text("No facts yet.", style = t.bodySmall, modifier = Modifier.testTag("health_data_facts_empty"))
                } else {
                    state.facts.groupBy { it.kind }.toSortedMap().forEach { (kind, rows) ->
                        Text(healthLabel(kind), style = t.titleSmall, color = c.primary)
                        rows.forEach { fact ->
                            HiveCard(Modifier.testTag("health_fact_${fact.id}")) {
                                Text(fact.title, style = t.titleSmall)
                                if (fact.detail.isNotBlank()) Text(fact.detail, style = t.bodySmall)
                                val value =
                                    fact.valueNum?.let { v ->
                                        listOfNotNull(healthNumber(v), fact.unit?.takeIf { it.isNotBlank() }).joinToString(" ")
                                    }
                                value?.let { Text("Value: $it", style = t.bodySmall) }
                                fact.observedOn?.let { Text("Observed: $it", style = t.bodySmall) }
                                fact.validUntil?.let { Text("Valid until: $it", style = t.bodySmall) }
                                fact.severity?.let { Text("Severity: ${healthLabel(it)}", style = t.bodySmall) }
                                Text("Visibility: ${healthLabel(fact.visibility)}", style = t.bodySmall)
                                if (fact.source == "hale" && fact.confirmedAt == null) {
                                    Text("Hale proposal — waiting for confirmation", style = t.bodySmall, color = c.primary)
                                }
                                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                    TextButton(
                                        onClick = { onEdit(fact) },
                                        modifier = Modifier.testTag("health_fact_edit_${fact.id}"),
                                    ) { Text("Edit") }
                                    if (fact.source == "hale" && fact.confirmedAt == null) {
                                        TextButton(
                                            onClick = { onConfirm(fact) },
                                            modifier = Modifier.testTag("health_fact_confirm_${fact.id}"),
                                        ) { Text("Confirm") }
                                    }
                                    TextButton(
                                        onClick = { pendingDelete = fact },
                                        modifier = Modifier.testTag("health_fact_delete_${fact.id}"),
                                    ) { Text("Delete") }
                                }
                            }
                        }
                    }
                }
                Text("Goals", style = t.titleMedium)
                if (state.goals.isEmpty()) {
                    Text("No goals yet.", style = t.bodySmall, modifier = Modifier.testTag("health_data_goals_empty"))
                } else {
                    state.goals.forEach { goal ->
                        HiveCard(Modifier.testTag("health_goal_${goal.id}")) {
                            Text("${goal.title}: ${goal.progressPct?.let { "${healthNumber(it)}%" } ?: "—"}", style = t.bodyMedium)
                            val current = goal.currentValue?.let(::healthNumber)
                            val target = goal.targetValue?.let(::healthNumber)
                            if (current != null ||
                                target != null
                            ) {
                                Text("Current: ${current ?: "—"} · Target: ${target ?: "—"}", style = t.bodySmall)
                            }
                        }
                    }
                }
                HiveCard(Modifier.testTag("health_data_web")) {
                    Text("Principles and documents", style = t.titleMedium)
                    Text("Manage principles, documents, memory and activity on the web.", style = t.bodySmall)
                    TextButton(onClick = onOpenConsole, modifier = Modifier.testTag("health_data_manage_web")) { Text("Manage on the web") }
                }
            }
    }
}
