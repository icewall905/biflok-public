package org.biflok.android.feature.calendar

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList

data class CalendarSettingsUiState(
    val loading: Boolean = true,
    val error: String? = null,
    val bee: BeeStateDto? = null,
    val draft: BeeSettingsDto = BeeSettingsDto(),
    val saved: BeeSettingsDto = BeeSettingsDto(),
    val saving: Boolean = false,
    val calendars: CalendarListDto? = null,
    val savedCalendars: CalendarSelectionRequest? = null,
    val calendarsError: String? = null,
    val calendarsBusy: Boolean = false,
    val testing: String? = null,
) {
    val dirty: Boolean get() = draft != saved
    val calendarsDirty: Boolean get() = calendars != null && selectionOf(calendars) != savedCalendars
    val timeValid: Boolean get() = !draft.morning.enabled || validClock(draft.morning.time)
}

/** The calendar bee's settings and the calendars shown, for the Calendar settings screen. */
class CalendarSettingsViewModel(
    private val repository: CalendarDataSource,
) : ViewModel() {
    private val _uiState = MutableStateFlow(CalendarSettingsUiState())
    val uiState: StateFlow<CalendarSettingsUiState> = _uiState.asStateFlow()
    private val _notices = Channel<String>(Channel.BUFFERED)
    val notices: Flow<String> = _notices.receiveAsFlow()

    init {
        load()
    }

    fun load() {
        _uiState.update { it.copy(loading = true, error = null) }
        viewModelScope.launch {
            when (val outcome = repository.bee()) {
                is Outcome.Ok ->
                    _uiState.update {
                        it.copy(loading = false, bee = outcome.value, draft = outcome.value.settings, saved = outcome.value.settings)
                    }
                is Outcome.Err -> _uiState.update { it.copy(loading = false, error = outcome.error.displayMessage) }
            }
        }
        loadCalendars(fresh = false)
    }

    fun loadCalendars(fresh: Boolean) {
        _uiState.update { it.copy(calendarsBusy = true, calendarsError = null) }
        viewModelScope.launch {
            when (val outcome = repository.calendars(fresh)) {
                is Outcome.Ok ->
                    _uiState.update {
                        it.copy(calendars = outcome.value, savedCalendars = selectionOf(outcome.value), calendarsBusy = false)
                    }
                is Outcome.Err -> _uiState.update { it.copy(calendarsError = outcome.error.displayMessage, calendarsBusy = false) }
            }
        }
    }

    fun edit(change: (BeeSettingsDto) -> BeeSettingsDto) = _uiState.update { it.copy(draft = change(it.draft)) }

    fun discard() = _uiState.update { it.copy(draft = it.saved) }

    fun save() {
        val state = _uiState.value
        if (!state.timeValid || state.saving) return
        _uiState.update { it.copy(saving = true) }
        viewModelScope.launch {
            when (val outcome = repository.saveBee(state.draft)) {
                is Outcome.Ok -> {
                    _uiState.update {
                        it.copy(saving = false, bee = outcome.value, draft = outcome.value.settings, saved = outcome.value.settings)
                    }
                    _notices.trySend("Saved.")
                }
                is Outcome.Err -> {
                    _uiState.update { it.copy(saving = false) }
                    _notices.trySend(outcome.error.displayMessage)
                }
            }
        }
    }

    fun toggleCalendar(url: String) = _uiState.update { state -> state.copy(calendars = state.calendars?.let { toggleShown(it, url) }) }

    fun makeDefault(url: String) = _uiState.update { state -> state.copy(calendars = state.calendars?.let { chooseDefault(it, url) }) }

    fun saveCalendars() {
        val list = _uiState.value.calendars ?: return
        _uiState.update { it.copy(calendarsBusy = true) }
        viewModelScope.launch {
            when (val outcome = repository.saveCalendars(selectionOf(list))) {
                is Outcome.Ok -> {
                    _uiState.update {
                        it.copy(calendars = outcome.value, savedCalendars = selectionOf(outcome.value), calendarsBusy = false)
                    }
                    _notices.trySend("Saved. The calendar, the chat and the calendar bee now use these calendars.")
                }
                is Outcome.Err -> {
                    _uiState.update { it.copy(calendarsBusy = false) }
                    _notices.trySend(outcome.error.displayMessage)
                }
            }
        }
    }

    fun sendTest(kind: String) {
        _uiState.update { it.copy(testing = kind) }
        viewModelScope.launch {
            val outcome = repository.testBee(kind)
            _uiState.update { it.copy(testing = null) }
            _notices.trySend(
                when (outcome) {
                    is Outcome.Ok -> "Sent. Look in your chat."
                    is Outcome.Err -> outcome.error.displayMessage
                },
            )
        }
    }

    companion object {
        fun factory(repository: CalendarDataSource): ViewModelProvider.Factory =
            viewModelFactory { initializer { CalendarSettingsViewModel(repository) } }
    }
}

@Composable
fun CalendarSettingsRouteScreen(viewModel: CalendarSettingsViewModel) {
    val state by viewModel.uiState.collectAsState()
    CalendarSettingsScreen(state, viewModel.notices, viewModel)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CalendarSettingsScreen(
    state: CalendarSettingsUiState,
    notices: Flow<String>,
    actions: CalendarSettingsViewModel,
    modifier: Modifier = Modifier,
) {
    val snackbar = remember { SnackbarHostState() }
    LaunchedEffect(notices) { notices.collect { snackbar.showSnackbar(it) } }
    Box(modifier.fillMaxSize().testTag("calendar_settings_screen")) {
        when {
            state.loading && state.bee == null -> LoadingList()
            state.error != null && state.bee == null -> ErrorState(message = state.error, onRetry = actions::load)
            else ->
                Column(
                    Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    val name = state.bee?.bee?.name ?: "Planner"
                    Text(
                        "What $name, your calendar bee, does for you in the chat.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    if (state.bee?.connected == false) {
                        Text(
                            "Connect a CalDAV calendar in your accounts on the web console first.",
                            color = MaterialTheme.colorScheme.error,
                        )
                    }
                    CalendarsCard(state, actions)
                    MorningCard(state, actions, name)
                    BeforeCard(state, actions, name)
                    AskCard()
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            onClick = actions::save,
                            enabled = state.dirty && state.timeValid && !state.saving,
                            modifier = Modifier.testTag("calendar_settings_save"),
                        ) { Text(if (state.saving) "Saving…" else "Save") }
                        OutlinedButton(onClick = actions::discard, enabled = state.dirty && !state.saving) { Text("Discard") }
                    }
                }
        }
        SnackbarHost(snackbar, Modifier.align(Alignment.BottomCenter).padding(16.dp))
    }
}

@Composable
private fun SettingsCard(
    title: String,
    description: String,
    content: @Composable () -> Unit,
) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            Text(description, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            content()
        }
    }
}

@Composable
private fun SwitchRow(
    label: String,
    checked: Boolean,
    enabled: Boolean = true,
    tag: String? = null,
    onChange: (Boolean) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().clickable(enabled = enabled) { onChange(!checked) },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
        Switch(
            checked = checked,
            onCheckedChange = onChange,
            enabled = enabled,
            modifier = if (tag != null) Modifier.testTag(tag) else Modifier,
        )
    }
}

@Composable
private fun CalendarsCard(
    state: CalendarSettingsUiState,
    actions: CalendarSettingsViewModel,
) {
    SettingsCard(
        "Calendars",
        "Every calendar on your account. Tick the ones to show here, in the chat and in the bee's notes, and choose where new events go.",
    ) {
        val list = state.calendars
        when {
            list == null && state.calendarsError != null -> Text(state.calendarsError, color = MaterialTheme.colorScheme.error)
            list == null -> Text("Asking your calendar server for its calendars…", style = MaterialTheme.typography.bodySmall)
            else ->
                list.calendars.forEach { item ->
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                        Box(
                            Modifier.size(12.dp).clip(CircleShape).background(
                                colorOf(item.color)?.let { Color(it) } ?: MaterialTheme.colorScheme.primary,
                            ),
                        )
                        Checkbox(
                            checked = item.shown,
                            enabled = !item.default && !state.calendarsBusy,
                            onCheckedChange = { actions.toggleCalendar(item.url) },
                        )
                        Column(Modifier.weight(1f)) {
                            Text(item.name, style = MaterialTheme.typography.bodyMedium)
                            if (!item.writable) {
                                Text(
                                    "Read-only",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                        if (item.writable) {
                            Text("New events", style = MaterialTheme.typography.labelSmall)
                            RadioButton(
                                selected = item.default,
                                onClick = { actions.makeDefault(item.url) },
                                enabled = !state.calendarsBusy,
                            )
                        }
                    }
                }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(
                onClick = actions::saveCalendars,
                enabled = state.calendarsDirty && !state.calendarsBusy,
                modifier = Modifier.testTag("calendar_settings_save_calendars"),
            ) { Text("Save calendars") }
            OutlinedButton(onClick = { actions.loadCalendars(fresh = true) }, enabled = !state.calendarsBusy) { Text("Look again") }
        }
    }
}

@Composable
private fun MorningCard(
    state: CalendarSettingsUiState,
    actions: CalendarSettingsViewModel,
    name: String,
) {
    val morning = state.draft.morning
    SettingsCard(
        "Morning note",
        "$name writes to you each morning with the day's events, clashes, back-to-back meetings and your longest free stretch.",
    ) {
        SwitchRow("Send me a morning note", morning.enabled, tag = "calendar_settings_morning") { on ->
            actions.edit { it.copy(morning = it.morning.copy(enabled = on)) }
        }
        OutlinedTextField(
            value = morning.time,
            onValueChange = { value -> actions.edit { it.copy(morning = it.morning.copy(time = value.take(5))) } },
            label = { Text("At (HH:MM, your time zone)") },
            enabled = morning.enabled,
            isError = !state.timeValid,
            supportingText = if (!state.timeValid) ({ Text("Use a time such as 07:30.") }) else null,
            singleLine = true,
            modifier = Modifier.fillMaxWidth().testTag("calendar_settings_time"),
        )
        SwitchRow("Also on Saturdays and Sundays", morning.weekends, morning.enabled) { on ->
            actions.edit { it.copy(morning = it.morning.copy(weekends = on)) }
        }
        SwitchRow("Skip days with nothing planned", morning.skipEmpty, morning.enabled) { on ->
            actions.edit { it.copy(morning = it.morning.copy(skipEmpty = on)) }
        }
        SwitchRow("Let the local model add a short summary and tips", morning.useModel, morning.enabled) { on ->
            actions.edit { it.copy(morning = it.morning.copy(useModel = on)) }
        }
        OutlinedButton(
            onClick = { actions.sendTest("morning") },
            enabled = state.bee?.connected == true && state.testing == null,
        ) { Text("Send today's note now") }
    }
}

@Composable
private fun BeforeCard(
    state: CalendarSettingsUiState,
    actions: CalendarSettingsViewModel,
    name: String,
) {
    val before = state.draft.before
    SettingsCard(
        "Before each event",
        "$name pings you shortly before a timed event starts, with where it is and its notes. All-day events are left out.",
    ) {
        SwitchRow("Ping me before events start", before.enabled, tag = "calendar_settings_before") { on ->
            actions.edit { it.copy(before = it.before.copy(enabled = on)) }
        }
        val choices = ((state.bee?.leadChoices ?: listOf(5, 10, 15, 30, 60, 120)) + before.minutes).distinct().sorted()
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            choices.take(6).forEach { minutes ->
                FilterChip(
                    selected = before.minutes == minutes,
                    onClick = { actions.edit { it.copy(before = it.before.copy(minutes = minutes)) } },
                    enabled = before.enabled,
                    label = { Text(if (minutes < 60) "${minutes}m" else "${minutes / 60}h") },
                )
            }
        }
        Text(leadLabel(before.minutes), style = MaterialTheme.typography.bodySmall)
        OutlinedButton(
            onClick = { actions.sendTest("event") },
            enabled = state.bee?.connected == true && state.testing == null,
        ) { Text("Send a sample ping") }
    }
}

@Composable
private fun AskCard() {
    SettingsCard(
        "Ask about your calendar",
        "Reply to a note, or ask anything in the chat: what is next, when you are free, what a meeting is about, " +
            "or to move, add or cancel an event. Deleting an event asks first.",
    ) {
        listOf("What's on tomorrow afternoon?", "When is the dentist, and where?", "Move my 1:1 with Anna to 14:00.").forEach {
            Text("“$it”", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}
