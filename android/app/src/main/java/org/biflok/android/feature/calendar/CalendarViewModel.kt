package org.biflok.android.feature.calendar

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime

enum class CalendarMode { Agenda, Day, Month }

enum class AssistTab { Briefing, Ask, FindTime }

/** The editor sheet: a new event, or one being changed. */
data class EditorState(
    val form: EventForm,
    val event: CalendarEventDto? = null,
    val saving: Boolean = false,
    val error: String? = null,
)

data class PrepState(
    val loading: Boolean = false,
    val result: PrepDto? = null,
    val error: String? = null,
)

data class ProposalItem(
    val proposal: ProposalDto,
    val state: String? = null,
)

data class ChatTurn(
    val role: String,
    val text: String,
    val proposals: List<ProposalItem> = emptyList(),
)

data class FindTimeState(
    val text: String = "",
    val durationMinutes: Int = 60,
    val days: Int = 7,
    val dayStart: String = "08:00",
    val dayEnd: String = "18:00",
    val weekdaysOnly: Boolean = true,
    val loading: Boolean = false,
    val result: FindTimeDto? = null,
)

data class CalendarUiState(
    val status: CalendarStatusDto? = null,
    val statusError: String? = null,
    val mode: CalendarMode = CalendarMode.Agenda,
    val selected: LocalDate = LocalDate.now(),
    val events: List<CalendarEventDto> = emptyList(),
    val source: String = "caldav",
    val calendars: List<CalendarInfoDto> = emptyList(),
    val defaultCalendar: String? = null,
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val error: String? = null,
    val opened: CalendarEventDto? = null,
    val prep: PrepState = PrepState(),
    val editor: EditorState? = null,
    val quickText: String = "",
    val quickBusy: Boolean = false,
    val drafts: List<EventDraftDto> = emptyList(),
    val assistantOpen: Boolean = false,
    val assistTab: AssistTab = AssistTab.Briefing,
    val briefingDays: Int = 1,
    val briefing: BriefingDto? = null,
    val briefingLoading: Boolean = false,
    val chat: List<ChatTurn> = emptyList(),
    val asking: Boolean = false,
    val findTime: FindTimeState = FindTimeState(),
) {
    val editable: Boolean get() = source != "household" && status?.connected != false
    val connected: Boolean get() = status?.connected == true || status?.household == true

    /** The days loaded for the current mode: start inclusive, end exclusive. */
    val range: Pair<LocalDate, LocalDate>
        get() =
            when (mode) {
                CalendarMode.Day -> selected to selected.plusDays(1)
                CalendarMode.Agenda -> selected to selected.plusDays(AGENDA_DAYS)
                CalendarMode.Month -> monthGrid(selected).let { it.first() to it.last().plusDays(1) }
            }

    companion object {
        const val AGENDA_DAYS = 30L
    }
}

class CalendarViewModel(
    private val repository: CalendarDataSource,
) : ViewModel() {
    private val _uiState = MutableStateFlow(CalendarUiState())
    val uiState: StateFlow<CalendarUiState> = _uiState.asStateFlow()

    private val _notices = Channel<String>(Channel.BUFFERED)
    val notices: Flow<String> = _notices.receiveAsFlow()

    private var loadJob: Job? = null

    /** A day, and maybe an event on it, that another screen asked to see. */
    private var target: Pair<LocalDate, String?>? = null

    init {
        viewModelScope.launch {
            when (val outcome = repository.status()) {
                is Outcome.Ok -> {
                    val status = outcome.value
                    _uiState.update { it.copy(status = status, selected = target?.first ?: todayIn(status.timezone)) }
                    if (status.connected || status.household) load() else _uiState.update { it.copy(loading = false) }
                }
                is Outcome.Err -> _uiState.update { it.copy(statusError = outcome.error.displayMessage, loading = false) }
            }
        }
    }

    private val zone: String? get() = _uiState.value.status?.timezone

    fun today(): LocalDate = todayIn(zone)

    fun now(): LocalDateTime = nowIn(zone)

    fun refresh() = load(refreshing = true)

    fun retry() = load()

    /** Shows [day] and, once its events are read, opens the event with that [eventKey] when it is still there. */
    fun openAt(
        day: LocalDate,
        key: String?,
    ) {
        target = day to key
        _uiState.update { it.copy(selected = day) }
        // Before the status is known, the first load picks the target up.
        if (_uiState.value.connected) load()
    }

    private fun load(refreshing: Boolean = false) {
        loadJob?.cancel()
        val (start, end) = _uiState.value.range
        _uiState.update { if (refreshing) it.copy(refreshing = true, error = null) else it.copy(loading = true, error = null) }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.events(start.toString(), end.toString())) {
                    is Outcome.Ok -> {
                        val wanted = target?.second
                        target = null
                        _uiState.update {
                            it.copy(
                                opened = outcome.value.events.firstOrNull { event -> eventKey(event) == wanted } ?: it.opened,
                                events = outcome.value.events,
                                source = outcome.value.source,
                                calendars = outcome.value.calendars,
                                defaultCalendar = outcome.value.defaultCalendar,
                                loading = false,
                                refreshing = false,
                            )
                        }
                    }
                    is Outcome.Err ->
                        _uiState.update { it.copy(error = outcome.error.displayMessage, loading = false, refreshing = false) }
                }
            }
    }

    fun setMode(mode: CalendarMode) {
        if (mode == _uiState.value.mode) return
        _uiState.update { it.copy(mode = mode) }
        load()
    }

    fun select(day: LocalDate) {
        val before = _uiState.value
        _uiState.update { it.copy(selected = day) }
        // A month view keeps its loaded grid while a day inside it is picked.
        if (before.mode != CalendarMode.Month || day !in monthGrid(before.selected)) load()
    }

    fun step(direction: Int) {
        val state = _uiState.value
        val next =
            when (state.mode) {
                CalendarMode.Day -> state.selected.plusDays(direction.toLong())
                CalendarMode.Agenda -> state.selected.plusDays(CalendarUiState.AGENDA_DAYS * direction)
                CalendarMode.Month -> state.selected.plusMonths(direction.toLong()).withDayOfMonth(1)
            }
        _uiState.update { it.copy(selected = next) }
        load()
    }

    fun goToday() {
        _uiState.update { it.copy(selected = today()) }
        load()
    }

    // --- Details, editor and writes -----------------------------------------------------------------

    fun open(event: CalendarEventDto?) = _uiState.update { it.copy(opened = event, prep = PrepState()) }

    fun newEvent(at: LocalDateTime? = null) {
        if (!_uiState.value.editable) return
        val start =
            at ?: run {
                // Today: the next half hour from now; another day: 09:00.
                val day = _uiState.value.selected
                val now = now()
                if (day == now.toLocalDate()) {
                    val next = now.withSecond(0).withNano(0).plusMinutes(1)
                    next.plusMinutes(((30 - next.minute % 30) % 30).toLong())
                } else {
                    day.atTime(9, 0)
                }
            }
        _uiState.update { it.copy(editor = EditorState(blankForm(start)), opened = null) }
    }

    fun edit(event: CalendarEventDto) = _uiState.update { it.copy(editor = EditorState(formOf(event), event), opened = null) }

    fun duplicate(event: CalendarEventDto) =
        _uiState.update { state ->
            val writable = writableCalendars(state.calendars, state.defaultCalendar).map { it.url }
            val form = formOf(event).copy(repeat = "")
            state.copy(
                editor = EditorState(form.copy(calendar = form.calendar.takeIf { it in writable }.orEmpty())),
                opened = null,
            )
        }

    fun openDraft(draft: EventDraftDto) = _uiState.update { it.copy(editor = EditorState(formOf(draft)), drafts = emptyList()) }

    fun updateForm(form: EventForm) = _uiState.update { it.copy(editor = it.editor?.copy(form = form, error = null)) }

    fun closeEditor() = _uiState.update { it.copy(editor = null) }

    fun save() {
        val editor = _uiState.value.editor ?: return
        if (editor.saving) return
        val event = editor.event
        if (!editor.form.valid) {
            _uiState.update { it.copy(editor = editor.copy(error = "Give the event a title and an end after its start.")) }
            return
        }
        _uiState.update { it.copy(editor = editor.copy(saving = true, error = null)) }
        viewModelScope.launch {
            val outcome: Outcome<*> =
                if (event == null) {
                    repository.create(createRequest(editor.form)!!)
                } else {
                    val body = changeBody(event, editor.form)!!
                    if (!changesSomething(body)) Outcome.Ok(Unit) else repository.update(body)
                }
            when (outcome) {
                is Outcome.Ok -> {
                    _uiState.update { it.copy(editor = null) }
                    _notices.trySend(if (event == null) "Added “${editor.form.title.trim()}”" else "Saved")
                    val day = editor.form.startDate
                    val (start, end) = _uiState.value.range
                    if (day.isBefore(start) || !day.isBefore(end)) select(day) else load(refreshing = true)
                }
                is Outcome.Err ->
                    _uiState.update { it.copy(editor = it.editor?.copy(saving = false, error = outcome.error.displayMessage)) }
            }
        }
    }

    /** Delete a whole event, or skip one occurrence of a repeating one. */
    fun delete(
        event: CalendarEventDto,
        onlyThisOne: Boolean,
    ) {
        val href = event.href ?: return
        viewModelScope.launch {
            val request =
                DeleteRequest(
                    href = href,
                    uid = event.uid,
                    scope = if (onlyThisOne) "occurrence" else "series",
                    occurrenceStart = if (onlyThisOne) event.start else null,
                )
            when (val outcome = repository.delete(request)) {
                is Outcome.Ok -> {
                    _uiState.update { it.copy(opened = null) }
                    _notices.trySend(if (onlyThisOne) "Skipped this occurrence" else "Deleted “${event.summary ?: "event"}”")
                    load(refreshing = true)
                }
                is Outcome.Err -> _notices.trySend(outcome.error.displayMessage)
            }
        }
    }

    fun prepare(event: CalendarEventDto) {
        val href = event.href ?: return
        val start = event.start ?: return
        _uiState.update { it.copy(prep = PrepState(loading = true)) }
        viewModelScope.launch {
            when (val outcome = repository.prep(PrepRequest(href, event.uid, start))) {
                is Outcome.Ok -> _uiState.update { it.copy(prep = PrepState(result = outcome.value)) }
                is Outcome.Err -> _uiState.update { it.copy(prep = PrepState(error = outcome.error.displayMessage)) }
            }
        }
    }

    /** Append the prep checklist and notes to the event's own notes. */
    fun savePrep(event: CalendarEventDto) {
        val prep = _uiState.value.prep.result ?: return
        val notes =
            listOfNotNull(
                event.description?.takeIf { it.isNotBlank() },
                prep.leaveBy,
                prep.notes,
                prep.checklist.takeIf { it.isNotEmpty() }?.joinToString("\n") { "☐ $it" },
            ).joinToString("\n\n").take(2000)
        val body = changeBody(event, formOf(event).copy(description = notes)) ?: return
        viewModelScope.launch {
            when (val outcome = repository.update(body)) {
                is Outcome.Ok -> {
                    _uiState.update { it.copy(opened = null, prep = PrepState()) }
                    _notices.trySend("Saved to the event's notes")
                    load(refreshing = true)
                }
                is Outcome.Err -> _notices.trySend(outcome.error.displayMessage)
            }
        }
    }

    // --- Quick add -----------------------------------------------------------------------------------

    fun setQuickText(text: String) = _uiState.update { it.copy(quickText = text.take(6000)) }

    fun quickAdd() {
        val text = _uiState.value.quickText.trim()
        if (text.isEmpty() || _uiState.value.quickBusy) return
        _uiState.update { it.copy(quickBusy = true) }
        viewModelScope.launch {
            when (val outcome = repository.quickAdd(text)) {
                is Outcome.Ok -> {
                    val drafts = outcome.value.drafts
                    _uiState.update { it.copy(quickBusy = false, quickText = "") }
                    if (drafts.size == 1) openDraft(drafts.first()) else _uiState.update { it.copy(drafts = drafts) }
                }
                is Outcome.Err -> {
                    _uiState.update { it.copy(quickBusy = false) }
                    _notices.trySend(outcome.error.displayMessage)
                }
            }
        }
    }

    fun dismissDrafts() = _uiState.update { it.copy(drafts = emptyList()) }

    fun addAllDrafts() {
        val drafts = _uiState.value.drafts
        _uiState.update { it.copy(drafts = emptyList()) }
        viewModelScope.launch {
            var added = 0
            for (draft in drafts) {
                val request = createRequest(formOf(draft)) ?: continue
                if (repository.create(request) is Outcome.Ok) added++
            }
            if (added > 0) _notices.trySend("Added $added event${if (added == 1) "" else "s"}")
            load(refreshing = true)
        }
    }

    // --- The assistant -------------------------------------------------------------------------------

    fun setAssistantOpen(open: Boolean) {
        _uiState.update { it.copy(assistantOpen = open) }
        if (open && _uiState.value.assistTab == AssistTab.Briefing && _uiState.value.briefing == null) loadBriefing()
    }

    fun setAssistTab(tab: AssistTab) {
        _uiState.update { it.copy(assistTab = tab) }
        if (tab == AssistTab.Briefing && _uiState.value.briefing == null) loadBriefing()
    }

    fun setBriefingDays(days: Int) {
        _uiState.update { it.copy(briefingDays = days) }
        loadBriefing()
    }

    fun loadBriefing() {
        val state = _uiState.value
        val start = if (state.briefingDays == -1) today().plusDays(1) else today()
        val days = if (state.briefingDays == -1) 1 else state.briefingDays
        _uiState.update { it.copy(briefingLoading = true) }
        viewModelScope.launch {
            when (val outcome = repository.briefing(BriefingRequest(start.toString(), days))) {
                is Outcome.Ok -> _uiState.update { it.copy(briefing = outcome.value, briefingLoading = false) }
                is Outcome.Err -> {
                    _uiState.update { it.copy(briefingLoading = false) }
                    _notices.trySend(outcome.error.displayMessage)
                }
            }
        }
    }

    fun ask(message: String) {
        val question = message.trim()
        if (question.isEmpty() || _uiState.value.asking) return
        val history =
            _uiState.value.chat
                .takeLast(10)
                .map { AskTurnDto(it.role, it.text) }
        _uiState.update { it.copy(chat = it.chat + ChatTurn("user", question), asking = true) }
        viewModelScope.launch {
            val turn =
                when (val outcome = repository.ask(AskRequest(question, history))) {
                    is Outcome.Ok -> ChatTurn("assistant", outcome.value.reply, outcome.value.proposals.map { ProposalItem(it) })
                    is Outcome.Err -> ChatTurn("assistant", outcome.error.displayMessage)
                }
            _uiState.update { it.copy(chat = it.chat + turn, asking = false) }
        }
    }

    private fun markProposal(
        turn: Int,
        index: Int,
        state: String?,
    ) = _uiState.update { current ->
        current.copy(
            chat =
                current.chat.mapIndexed { at, item ->
                    if (at != turn) {
                        item
                    } else {
                        item.copy(proposals = item.proposals.mapIndexed { inner, p -> if (inner == index) p.copy(state = state) else p })
                    }
                },
        )
    }

    /** Apply one suggestion; only this, called from its own button, ever writes what the model proposed. */
    fun applyProposal(
        turn: Int,
        index: Int,
    ) {
        val proposal =
            _uiState.value.chat
                .getOrNull(turn)
                ?.proposals
                ?.getOrNull(index)
                ?.proposal ?: return
        markProposal(turn, index, "busy")
        viewModelScope.launch {
            val outcome: Outcome<*> =
                when (proposal.action) {
                    "create" -> proposal.draft?.let { createRequest(formOf(it)) }?.let { repository.create(it) }
                    "delete" -> proposal.event?.href?.let { repository.delete(DeleteRequest(it, proposal.event.uid)) }
                    else -> {
                        val event = proposal.event
                        val changes = proposal.changes
                        val body: JsonObject? = if (event != null && changes != null) proposalBody(event, changes) else null
                        body?.let { repository.update(it) }
                    }
                } ?: Outcome.Err(ApiError.Validation("That suggestion changes nothing that can be saved."))
            when (outcome) {
                is Outcome.Ok -> {
                    markProposal(turn, index, "applied")
                    load(refreshing = true)
                }
                is Outcome.Err -> {
                    markProposal(turn, index, null)
                    _notices.trySend(outcome.error.displayMessage)
                }
            }
        }
    }

    fun dismissProposal(
        turn: Int,
        index: Int,
    ) = markProposal(turn, index, "dismissed")

    fun updateFindTime(state: FindTimeState) = _uiState.update { it.copy(findTime = state) }

    fun findTime(useWords: Boolean) {
        val find = _uiState.value.findTime
        _uiState.update { it.copy(findTime = find.copy(loading = true)) }
        viewModelScope.launch {
            val request =
                FindTimeRequest(
                    text = find.text.trim().takeIf { useWords && it.isNotEmpty() },
                    durationMinutes = find.durationMinutes,
                    start = today().toString(),
                    days = find.days,
                    dayStart = find.dayStart,
                    dayEnd = find.dayEnd,
                    weekdaysOnly = find.weekdaysOnly,
                )
            when (val outcome = repository.findTime(request)) {
                is Outcome.Ok -> _uiState.update { it.copy(findTime = it.findTime.copy(loading = false, result = outcome.value)) }
                is Outcome.Err -> {
                    _uiState.update { it.copy(findTime = it.findTime.copy(loading = false)) }
                    _notices.trySend(outcome.error.displayMessage)
                }
            }
        }
    }

    /** A found slot opens the editor with it, titled as the request said. */
    fun useSlot(slot: SlotDto) {
        val start = wallOf(slot.start) ?: return
        val end = wallOf(slot.end) ?: start.plusHours(1)
        val title =
            _uiState.value.findTime.result
                ?.title
                .orEmpty()
        _uiState.update {
            it.copy(
                editor =
                    EditorState(
                        blankForm(start).copy(title = title, endDate = end.toLocalDate(), endTime = end.toLocalTime()),
                    ),
            )
        }
    }

    companion object {
        fun factory(repository: CalendarDataSource): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = CalendarViewModel(repository) as T
            }

        /** A day-timeline tap rounds down to the half hour. */
        fun slotAt(
            day: LocalDate,
            minutes: Int,
        ): LocalDateTime = day.atTime(LocalTime.of(0, 0)).plusMinutes(((minutes / 30) * 30).coerceIn(0, 1410).toLong())
    }
}
