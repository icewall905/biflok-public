package org.biflok.android.feature.me

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.AppContainer
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

data class RemindersUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val upcoming: List<MeJobDto> = emptyList(),
    val delivered: List<MeJobDto> = emptyList(),
    val schedules: List<MeScheduleDto> = emptyList(),
    val error: String? = null,
    val actionError: String? = null,
    val notice: String? = null,
    val busyJobId: Long? = null,
    val busyScheduleId: Long? = null,
    val draft: ReminderDraft? = null,
)

/** The "New reminder" sheet: what the person typed and what the server says it means. */
data class ReminderDraft(
    val message: String = "",
    val whenText: String = "",
    val preview: String? = null,
    val previewAt: String? = null,
    val previewError: String? = null,
    val saving: Boolean = false,
    val error: String? = null,
) {
    val canSave: Boolean get() = message.isNotBlank() && whenText.isNotBlank() && !saving
}

class RemindersViewModel(
    private val repository: MeDataSource,
) : ViewModel() {
    private val _uiState = MutableStateFlow(RemindersUiState())
    val uiState: StateFlow<RemindersUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null

    init {
        load()
    }

    fun refresh() {
        load()
    }

    fun retry() {
        load()
    }

    private fun load() {
        if (loadJob?.isActive == true) return
        val hasData =
            _uiState.value.upcoming.isNotEmpty() ||
                _uiState.value.delivered.isNotEmpty() ||
                _uiState.value.schedules.isNotEmpty()
        _uiState.update {
            if (hasData) {
                it.copy(refreshing = true, error = null)
            } else {
                it.copy(loading = true, refreshing = false, error = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                val jobsOutcome = repository.listJobs(history = false)
                val historyOutcome = repository.listJobs(history = true)
                val schedulesOutcome = repository.listSchedules()
                val current = _uiState.value
                val jobs = (jobsOutcome as? Outcome.Ok)?.value
                val history = (historyOutcome as? Outcome.Ok)?.value
                val upcoming =
                    if (jobs != null) {
                        splitReminderJobs(jobs, history.orEmpty()).upcoming
                    } else {
                        current.upcoming
                    }
                val delivered =
                    if (history != null) {
                        splitReminderJobs(jobs.orEmpty(), history).delivered
                    } else {
                        current.delivered
                    }
                val schedules = (schedulesOutcome as? Outcome.Ok)?.value ?: current.schedules
                val errors =
                    listOfNotNull(
                        (jobsOutcome as? Outcome.Err)?.error,
                        (historyOutcome as? Outcome.Err)?.error,
                        (schedulesOutcome as? Outcome.Err)?.error,
                    )
                _uiState.update {
                    it.copy(
                        loading = false,
                        refreshing = false,
                        upcoming = upcoming,
                        delivered = delivered,
                        schedules = schedules,
                        error = errors.firstOrNull()?.displayMessage,
                    )
                }
            }
    }

    fun acknowledge(jobId: Long) {
        if (_uiState.value.busyJobId != null || _uiState.value.busyScheduleId != null) return
        _uiState.update { it.copy(busyJobId = jobId, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val outcome = repository.acknowledgeJob(jobId)) {
                is Outcome.Ok -> {
                    val acknowledgedAt = outcome.value.acknowledgedAt
                    _uiState.update { current ->
                        current.copy(
                            busyJobId = null,
                            actionError = null,
                            notice = "Marked as received.",
                            delivered =
                                current.delivered.map { job ->
                                    if (job.id == jobId) {
                                        job.copy(acknowledgedAt = acknowledgedAt ?: job.acknowledgedAt)
                                    } else {
                                        job
                                    }
                                },
                        )
                    }
                }
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(busyJobId = null, actionError = outcome.error.displayMessage)
                    }
                }
            }
        }
    }

    fun snooze(
        jobId: Long,
        minutes: Int = SnoozeRequest.DEFAULT_SNOOZE_MINUTES,
    ) {
        if (_uiState.value.busyJobId != null || _uiState.value.busyScheduleId != null) return
        _uiState.update { it.copy(busyJobId = jobId, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val outcome = repository.snoozeJob(jobId, minutes)) {
                is Outcome.Ok -> {
                    val result = outcome.value
                    _uiState.update { current ->
                        current.copy(
                            busyJobId = null,
                            actionError = null,
                            notice =
                                if (result.status.equals("cancelled", ignoreCase = true)) {
                                    "The previous snooze was cancelled."
                                } else {
                                    "Reminder snoozed."
                                },
                            delivered =
                                current.delivered.map { job ->
                                    if (job.id == jobId) {
                                        job.copy(
                                            snoozedDueAt = result.dueAt ?: job.snoozedDueAt,
                                            snoozedStatus = result.status ?: job.snoozedStatus,
                                        )
                                    } else {
                                        job
                                    }
                                },
                        )
                    }
                }
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(busyJobId = null, actionError = outcome.error.displayMessage)
                    }
                }
            }
        }
    }

    fun pauseSchedule(scheduleId: Long) {
        if (_uiState.value.busyScheduleId != null || _uiState.value.busyJobId != null) return
        _uiState.update { it.copy(busyScheduleId = scheduleId, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val outcome = repository.pauseSchedule(scheduleId)) {
                is Outcome.Ok -> applyScheduleChange(scheduleId, outcome.value, "Paused.")
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(busyScheduleId = null, actionError = outcome.error.displayMessage)
                    }
                }
            }
        }
    }

    fun resumeSchedule(scheduleId: Long) {
        if (_uiState.value.busyScheduleId != null || _uiState.value.busyJobId != null) return
        _uiState.update { it.copy(busyScheduleId = scheduleId, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val outcome = repository.resumeSchedule(scheduleId)) {
                is Outcome.Ok -> applyScheduleChange(scheduleId, outcome.value, "Resumed.")
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(busyScheduleId = null, actionError = outcome.error.displayMessage)
                    }
                }
            }
        }
    }

    private var previewJob: Job? = null

    fun openDraft() {
        if (_uiState.value.draft == null) _uiState.update { it.copy(draft = ReminderDraft()) }
    }

    fun closeDraft() {
        previewJob?.cancel()
        _uiState.update { it.copy(draft = null) }
    }

    fun onDraftMessageChange(message: String) {
        _uiState.update { it.copy(draft = it.draft?.copy(message = message, error = null)) }
    }

    /** Asks the server how it reads [whenText] after a short pause in typing, so the sheet can echo it. */
    fun onDraftWhenChange(whenText: String) {
        _uiState.update { it.copy(draft = it.draft?.copy(whenText = whenText, error = null)) }
        previewJob?.cancel()
        if (whenText.isBlank()) {
            _uiState.update { it.copy(draft = it.draft?.copy(preview = null, previewAt = null, previewError = null)) }
            return
        }
        previewJob =
            viewModelScope.launch {
                delay(WHEN_PREVIEW_DEBOUNCE_MS)
                val outcome = repository.parseWhen(whenText)
                _uiState.update { current ->
                    val draft = current.draft ?: return@update current
                    if (draft.whenText != whenText) return@update current
                    when (outcome) {
                        is Outcome.Ok ->
                            current.copy(
                                draft = draft.copy(preview = outcome.value.echo, previewAt = outcome.value.at, previewError = null),
                            )
                        is Outcome.Err ->
                            current.copy(
                                draft = draft.copy(preview = null, previewAt = null, previewError = outcome.error.displayMessage),
                            )
                    }
                }
            }
    }

    fun saveDraft() {
        val draft = _uiState.value.draft ?: return
        if (!draft.canSave) return
        // A repetition ("every weekday at 7") goes as repeat, with its first firing as the moment.
        val repeat = draft.whenText.takeIf { REPEAT_PHRASE.containsMatchIn(it) }
        val moment = if (repeat != null) draft.previewAt else draft.whenText
        if (moment.isNullOrBlank()) {
            _uiState.update { it.copy(draft = draft.copy(error = "Biflok has not worked out when that is yet.")) }
            return
        }
        _uiState.update { it.copy(draft = draft.copy(saving = true, error = null)) }
        viewModelScope.launch {
            when (val outcome = repository.createReminder(draft.message, moment, repeat)) {
                is Outcome.Ok ->
                    _uiState.update { current ->
                        current.copy(
                            draft = null,
                            notice = outcome.value.echo?.takeIf { it.isNotBlank() } ?: "Reminder set.",
                            schedules = listOf(outcome.value) + current.schedules.filter { it.id != outcome.value.id },
                        )
                    }
                is Outcome.Err ->
                    _uiState.update {
                        it.copy(draft = it.draft?.copy(saving = false, error = outcome.error.displayMessage))
                    }
            }
        }
    }

    fun deleteSchedule(scheduleId: Long) {
        if (_uiState.value.busyScheduleId != null || _uiState.value.busyJobId != null) return
        _uiState.update { it.copy(busyScheduleId = scheduleId, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val outcome = repository.deleteSchedule(scheduleId)) {
                is Outcome.Ok ->
                    _uiState.update { current ->
                        current.copy(
                            busyScheduleId = null,
                            notice = "Reminder deleted.",
                            schedules = current.schedules.filter { it.id != scheduleId },
                        )
                    }
                is Outcome.Err ->
                    _uiState.update {
                        it.copy(busyScheduleId = null, actionError = outcome.error.displayMessage)
                    }
            }
        }
    }

    private fun applyScheduleChange(
        scheduleId: Long,
        schedule: MeScheduleDto,
        fallbackNotice: String,
    ) {
        _uiState.update { current ->
            current.copy(
                busyScheduleId = null,
                actionError = null,
                notice = schedule.echo?.takeIf { it.isNotBlank() } ?: fallbackNotice,
                schedules =
                    current.schedules.map { existing ->
                        if (existing.id == scheduleId) schedule else existing
                    },
            )
        }
    }

    companion object {
        private const val WHEN_PREVIEW_DEBOUNCE_MS = 450L

        /** Phrases the server reads as a repetition rather than one moment (me_api.parse_when). */
        private val REPEAT_PHRASE =
            Regex("""^\s*(every|each|daily|hourly|weekly|monthly|weekdays|weekends)\b""", RegexOption.IGNORE_CASE)

        fun factory(repository: MeDataSource): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = RemindersViewModel(repository) as T
            }

        fun factory(container: AppContainer): ViewModelProvider.Factory = factory(MeRepository.fromContainer(container))
    }
}
