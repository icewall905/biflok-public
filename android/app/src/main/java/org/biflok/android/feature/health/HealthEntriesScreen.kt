package org.biflok.android.feature.health

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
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
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.util.UUID

internal class HealthVmFactory(
    private val create: () -> ViewModel,
) : ViewModelProvider.Factory {
    @Suppress("UNCHECKED_CAST")
    override fun <T : ViewModel> create(modelClass: Class<T>): T = create() as T
}

internal fun parseHealthDate(raw: String): LocalDate? = runCatching { LocalDate.parse(raw.trim()) }.getOrNull()

internal fun parseHealthTime(raw: String): LocalTime? = runCatching { LocalTime.parse(raw.trim()) }.getOrNull()

internal fun validHealthDouble(raw: String): Double? = raw.trim().toDoubleOrNull()?.takeIf { it.isFinite() }

internal fun parseHealthConfig(raw: String): JsonObject? =
    runCatching { BiflokJson.parseToJsonElement(raw.trim()) as? JsonObject }.getOrNull()

internal fun optDate(
    raw: String,
    label: String,
): Pair<LocalDate?, String?> {
    val text = raw.trim()
    if (text.isEmpty()) return null to null
    val date = parseHealthDate(text) ?: return null to "$label must be YYYY-MM-DD."
    return date to null
}

internal fun optDouble(
    raw: String,
    label: String,
): Pair<Double?, String?> {
    val text = raw.trim()
    if (text.isEmpty()) return null to null
    val value = validHealthDouble(text) ?: return null to "$label must be a number."
    return value to null
}

@Composable
internal fun HealthField(
    label: String,
    value: String,
    onChange: (String) -> Unit,
    tag: String,
    keyboardType: KeyboardType = KeyboardType.Text,
    singleLine: Boolean = true,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        label = { Text(label) },
        singleLine = singleLine,
        maxLines = if (singleLine) 1 else 4,
        keyboardOptions = KeyboardOptions(keyboardType = keyboardType),
        modifier = Modifier.fillMaxWidth().testTag(tag),
    )
}

enum class HealthEntryKind(
    val key: String,
    val label: String,
) {
    Weight("weight", "Weight"),
    Bp("bp", "Blood pressure"),
    BodyComp("body-comp", "Body composition"),
    Symptom("symptom", "Symptom"),
}

data class HealthEntryForm(
    val kind: HealthEntryKind = HealthEntryKind.Weight,
    val date: String = LocalDate.now().toString(),
    val time: String =
        LocalTime
            .now()
            .withSecond(0)
            .withNano(0)
            .toString(),
    val systolic: String = "",
    val diastolic: String = "",
    val pulse: String = "",
    val bodyFat: String = "",
    val muscleMass: String = "",
    val symptom: String = "",
    val severity: String = "3",
    val notes: String = "",
    val weightKg: String = "",
    val source: String = "agent",
)

data class HealthEntriesUiState(
    val form: HealthEntryForm = HealthEntryForm(),
    val idempotencyKey: String = UUID.randomUUID().toString(),
    val submitting: Boolean = false,
    val error: String? = null,
    val notice: String? = null,
)

internal fun entryFields(form: HealthEntryForm): Pair<Map<String, String>?, String?> {
    val date = parseHealthDate(form.date) ?: return null to "Enter a valid date (YYYY-MM-DD)."
    return when (form.kind) {
        HealthEntryKind.Weight -> {
            val weight =
                validHealthDouble(form.weightKg)?.takeIf { it in 25.0..300.0 } ?: return null to "Weight must be between 25 and 300 kg."
            val source = form.source.trim().ifEmpty { "agent" }
            if (source.length > 20) return null to "Source must be at most 20 characters."
            mapOf("date" to date.toString(), "weight_kg" to healthNumber(weight), "source" to source) to null
        }
        HealthEntryKind.Bp -> {
            val time = parseHealthTime(form.time) ?: return null to "Enter a valid time (HH:MM)."
            val systolic = form.systolic.trim().toIntOrNull() ?: return null to "Systolic and diastolic must be whole numbers."
            val diastolic = form.diastolic.trim().toIntOrNull() ?: return null to "Systolic and diastolic must be whole numbers."
            val pulse =
                form.pulse.trim().takeIf { it.isNotEmpty() }?.let {
                    it.toIntOrNull()
                        ?: return null to "Pulse must be a whole number."
                }
            val measured =
                date
                    .atTime(time)
                    .atZone(ZoneId.systemDefault())
                    .toOffsetDateTime()
                    .toString()
            buildMap {
                put("measured_at", measured)
                put("systolic", systolic.toString())
                put("diastolic", diastolic.toString())
                pulse?.let { put("pulse", it.toString()) }
            } to null
        }
        HealthEntryKind.BodyComp -> {
            val (fat, fatError) = optDouble(form.bodyFat, "Body fat")
            if (fatError != null) return null to fatError
            val (muscle, muscleError) = optDouble(form.muscleMass, "Muscle mass")
            if (muscleError != null) return null to muscleError
            buildMap {
                put("date", date.toString())
                fat?.let { put("body_fat_pct", healthNumber(it)) }
                muscle?.let { put("muscle_mass_kg", healthNumber(it)) }
            } to null
        }
        HealthEntryKind.Symptom -> {
            val symptom = form.symptom.trim()
            if (symptom.isEmpty() || symptom.length > 200) return null to "Enter a symptom (1–200 characters)."
            val severity =
                form.severity
                    .trim()
                    .toIntOrNull()
                    ?.takeIf { it in 1..5 } ?: return null to "Severity must be 1–5."
            val notes = form.notes.trim()
            if (notes.length > 2000) return null to "Notes must be at most 2000 characters."
            buildMap {
                put("date", date.toString())
                put("symptom", symptom)
                put("severity", severity.toString())
                if (notes.isNotEmpty()) put("notes", notes)
            } to null
        }
    }
}

class HealthEntriesViewModel(
    private val repository: HealthRepository,
) : ViewModel() {
    private val _uiState = MutableStateFlow(HealthEntriesUiState())
    val uiState: StateFlow<HealthEntriesUiState> = _uiState.asStateFlow()

    fun onFormChange(form: HealthEntryForm) = _uiState.update { it.copy(form = form, error = null, notice = null) }

    fun submit() {
        val state = _uiState.value
        if (state.submitting) return
        val (fields, error) = entryFields(state.form)
        if (fields == null) {
            _uiState.update { it.copy(error = error, notice = null) }
            return
        }
        _uiState.update { it.copy(submitting = true, error = null, notice = null) }
        viewModelScope.launch {
            when (val result = repository.submitEntry(state.form.kind.key, fields, state.idempotencyKey)) {
                is Outcome.Ok ->
                    _uiState.update {
                        it.copy(
                            submitting = false,
                            notice = "Saved: ${result.value}",
                            form = HealthEntryForm(kind = it.form.kind, date = it.form.date, time = it.form.time),
                            idempotencyKey = UUID.randomUUID().toString(),
                        )
                    }
                is Outcome.Err -> _uiState.update { it.copy(submitting = false, error = result.error.displayMessage) }
            }
        }
    }

    companion object {
        fun factory(repository: HealthRepository): ViewModelProvider.Factory = HealthVmFactory { HealthEntriesViewModel(repository) }
    }
}

@Composable
fun HealthEntriesScreen(
    state: HealthEntriesUiState,
    onFormChange: (HealthEntryForm) -> Unit,
    onSubmit: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val t = MaterialTheme.typography
    val c = MaterialTheme.colorScheme
    val form = state.form
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp)
                .testTag("health_entries_screen"),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Health entries", style = t.headlineMedium)
        TabRow(selectedTabIndex = form.kind.ordinal) {
            HealthEntryKind.entries.forEach { kind ->
                Tab(
                    selected = form.kind == kind,
                    onClick = { onFormChange(form.copy(kind = kind)) },
                    text = { Text(kind.label) },
                    modifier = Modifier.testTag("health_entries_kind_${kind.key}"),
                )
            }
        }
        HealthField("Date (YYYY-MM-DD)", form.date, { onFormChange(form.copy(date = it)) }, "health_entries_date")
        when (form.kind) {
            HealthEntryKind.Weight -> {
                HealthField(
                    "Weight (kg)",
                    form.weightKg,
                    { onFormChange(form.copy(weightKg = it)) },
                    "health_entries_weight",
                    KeyboardType.Decimal,
                )
                HealthField("Source", form.source, { onFormChange(form.copy(source = it)) }, "health_entries_source")
            }
            HealthEntryKind.Bp -> {
                HealthField("Time (HH:MM)", form.time, { onFormChange(form.copy(time = it)) }, "health_entries_time")
                HealthField(
                    "Systolic",
                    form.systolic,
                    { onFormChange(form.copy(systolic = it)) },
                    "health_entries_systolic",
                    KeyboardType.Number,
                )
                HealthField(
                    "Diastolic",
                    form.diastolic,
                    { onFormChange(form.copy(diastolic = it)) },
                    "health_entries_diastolic",
                    KeyboardType.Number,
                )
                HealthField(
                    "Pulse (optional)",
                    form.pulse,
                    { onFormChange(form.copy(pulse = it)) },
                    "health_entries_pulse",
                    KeyboardType.Number,
                )
            }
            HealthEntryKind.BodyComp -> {
                HealthField(
                    "Body fat (%)",
                    form.bodyFat,
                    { onFormChange(form.copy(bodyFat = it)) },
                    "health_entries_body_fat",
                    KeyboardType.Decimal,
                )
                HealthField("Muscle mass (kg)", form.muscleMass, {
                    onFormChange(form.copy(muscleMass = it))
                }, "health_entries_muscle_mass", KeyboardType.Decimal)
            }
            HealthEntryKind.Symptom -> {
                HealthField("Symptom", form.symptom, { onFormChange(form.copy(symptom = it)) }, "health_entries_symptom")
                HealthField(
                    "Severity (1–5)",
                    form.severity,
                    { onFormChange(form.copy(severity = it)) },
                    "health_entries_severity",
                    KeyboardType.Number,
                )
                HealthField(
                    "Notes (optional)",
                    form.notes,
                    { onFormChange(form.copy(notes = it)) },
                    "health_entries_notes",
                    singleLine = false,
                )
            }
        }
        state.error?.let { Text(it, style = t.bodyMedium, color = c.error, modifier = Modifier.testTag("health_entries_error")) }
        state.notice?.let { Text(it, style = t.bodyMedium, color = c.primary, modifier = Modifier.testTag("health_entries_notice")) }
        Button(onClick = onSubmit, enabled = !state.submitting, modifier = Modifier.testTag("health_entries_submit")) {
            Text(if (state.submitting) "Saving…" else "Save entry")
        }
    }
}
