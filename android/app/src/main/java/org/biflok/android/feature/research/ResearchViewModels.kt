package org.biflok.android.feature.research

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

data class ResearchListUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val loadingMore: Boolean = false,
    val reports: List<ResearchSummaryDto> = emptyList(),
    val more: Boolean = false,
    val creating: Boolean = false,
    val error: String? = null,
    val actionError: String? = null,
)

class ResearchListViewModel(
    private val repository: ResearchDataSource,
    private val events: ResearchEventSource? = null,
) : ViewModel() {
    private val _state = MutableStateFlow(ResearchListUiState())
    val state: StateFlow<ResearchListUiState> = _state.asStateFlow()

    val isAdmin: Boolean get() = repository.isAdmin
    val endpointFamily: ResearchEndpointFamily get() = repository.endpointFamily

    init {
        load(initial = true)
    }

    fun refresh() {
        load(initial = _state.value.reports.isEmpty() && _state.value.error == null)
    }

    fun retry() {
        load(initial = true)
    }

    fun onLiveEvent() {
        load(initial = false)
    }

    fun loadMore() {
        val current = _state.value
        if (current.loadingMore || current.loading || !current.more) return
        val before = current.reports.lastOrNull()?.id ?: return
        _state.update { it.copy(loadingMore = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.listReports(before = before)) {
                is Outcome.Ok -> {
                    _state.update { state ->
                        val known = state.reports.map { it.id }.toSet()
                        state.copy(
                            loadingMore = false,
                            reports = state.reports + result.value.reports.filter { it.id !in known },
                            more = result.value.more,
                        )
                    }
                }
                is Outcome.Err -> {
                    _state.update {
                        it.copy(loadingMore = false, actionError = result.error.displayMessage)
                    }
                }
            }
        }
    }

    fun createReport(
        question: String,
        depth: String,
        onCreated: (Int) -> Unit,
    ) {
        val trimmed = question.trim()
        if (trimmed.length < MIN_QUESTION_LENGTH) {
            _state.update { it.copy(actionError = SHORT_QUESTION_MESSAGE) }
            return
        }
        if (_state.value.creating) return
        _state.update { it.copy(creating = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.startReport(trimmed, depth)) {
                is Outcome.Ok -> {
                    _state.update { it.copy(creating = false, actionError = null) }
                    onCreated(result.value.reportId)
                }
                is Outcome.Err -> {
                    _state.update {
                        it.copy(creating = false, actionError = result.error.displayMessage)
                    }
                }
            }
        }
    }

    fun dismissActionError() {
        _state.update { it.copy(actionError = null) }
    }

    fun refreshEvents(): Flow<ResearchEvent> = events?.debouncedRefresh() ?: emptyFlow()

    private fun load(initial: Boolean) {
        if (!initial && _state.value.refreshing) return
        _state.update {
            if (initial) {
                it.copy(loading = true, refreshing = false, error = null)
            } else {
                it.copy(refreshing = true, error = null)
            }
        }
        viewModelScope.launch {
            when (val result = repository.listReports()) {
                is Outcome.Ok -> {
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            reports = result.value.reports,
                            more = result.value.more,
                            error = null,
                        )
                    }
                }
                is Outcome.Err -> {
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            error = result.error.displayMessage,
                        )
                    }
                }
            }
        }
    }

    companion object {
        const val MIN_QUESTION_LENGTH = 5
        const val SHORT_QUESTION_MESSAGE = "Ask a full question."

        fun factory(
            repository: ResearchDataSource,
            events: ResearchEventSource? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = ResearchListViewModel(repository, events) as T
            }
    }
}

data class ResearchReportUiState(
    val reportId: Int = 0,
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val report: ResearchReportDto? = null,
    val sources: List<ResearchSourceDto> = emptyList(),
    val acting: Boolean = false,
    val error: String? = null,
    val actionError: String? = null,
)

class ResearchReportViewModel(
    private val repository: ResearchDataSource,
    private val reportId: Int,
    private val events: ResearchEventSource? = null,
) : ViewModel() {
    private val _state = MutableStateFlow(ResearchReportUiState(reportId = reportId))
    val state: StateFlow<ResearchReportUiState> = _state.asStateFlow()

    val isAdmin: Boolean get() = repository.isAdmin
    val endpointFamily: ResearchEndpointFamily get() = repository.endpointFamily

    init {
        load(initial = true)
    }

    fun refresh() {
        load(initial = _state.value.report == null)
    }

    fun retry() {
        load(initial = true)
    }

    fun onLiveEvent(event: ResearchEvent) {
        val matches =
            when (event) {
                ResearchEvent.Reset -> true
                is ResearchEvent.Status -> event.reportId == null || event.reportId == reportId
            }
        if (matches) load(initial = false)
    }

    fun cancelReport() {
        if (_state.value.acting) return
        _state.update { it.copy(acting = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.cancelReport(reportId)) {
                is Outcome.Ok -> {
                    _state.update { current ->
                        current.copy(
                            acting = false,
                            actionError = null,
                            report = current.report?.copy(status = result.value.status) ?: current.report,
                        )
                    }
                    if (normalizeResearchStatus(result.value.status) != "cancelled") {
                        // The server returns the current status when the report finished
                        // before the cancel arrived; reload the full report and sources.
                        load(initial = false)
                    }
                }
                is Outcome.Err -> {
                    _state.update {
                        it.copy(acting = false, actionError = result.error.displayMessage)
                    }
                }
            }
        }
    }

    fun deleteReport(onDeleted: () -> Unit = {}) {
        if (_state.value.acting) return
        _state.update { it.copy(acting = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.deleteReport(reportId)) {
                is Outcome.Ok -> {
                    _state.update { it.copy(acting = false, actionError = null) }
                    onDeleted()
                }
                is Outcome.Err -> {
                    _state.update {
                        it.copy(acting = false, actionError = result.error.displayMessage)
                    }
                }
            }
        }
    }

    fun dismissActionError() {
        _state.update { it.copy(actionError = null) }
    }

    fun refreshEvents(): Flow<ResearchEvent> = events?.debouncedRefresh(reportId) ?: emptyFlow()

    private fun load(initial: Boolean) {
        if (!initial && _state.value.refreshing) return
        _state.update {
            if (initial) {
                it.copy(loading = true, refreshing = false, error = null)
            } else {
                it.copy(refreshing = true, error = null)
            }
        }
        viewModelScope.launch {
            when (val result = repository.getReport(reportId)) {
                is Outcome.Ok -> {
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            report = result.value.report,
                            sources = result.value.sources.sortedBy { source -> source.n },
                            error = null,
                        )
                    }
                }
                is Outcome.Err -> {
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            error = result.error.displayMessage,
                        )
                    }
                }
            }
        }
    }

    companion object {
        fun factory(
            repository: ResearchDataSource,
            reportId: Int,
            events: ResearchEventSource? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = ResearchReportViewModel(repository, reportId, events) as T
            }
    }
}
