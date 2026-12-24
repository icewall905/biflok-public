package org.biflok.android.feature.automations

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

data class AutomationsUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val stale: Boolean = false,
    val automations: List<AutomationDto> = emptyList(),
    val error: String? = null,
)

class AutomationsViewModel(
    private val repository: AutomationsRepository,
) : ViewModel() {
    private val _uiState = MutableStateFlow(AutomationsUiState())
    val uiState: StateFlow<AutomationsUiState> = _uiState.asStateFlow()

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
        val hasData = _uiState.value.automations.isNotEmpty()
        _uiState.update {
            if (hasData) {
                it.copy(refreshing = true, error = null)
            } else {
                it.copy(loading = true, error = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.listAutomations()) {
                    is Outcome.Ok -> {
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                stale = false,
                                error = null,
                                automations = sortAutomations(outcome.value.automations),
                            )
                        }
                    }
                    is Outcome.Err -> {
                        val message = outcome.error.displayMessage
                        _uiState.update { current ->
                            if (current.automations.isEmpty()) {
                                current.copy(
                                    loading = false,
                                    refreshing = false,
                                    stale = false,
                                    error = message,
                                )
                            } else {
                                current.copy(
                                    loading = false,
                                    refreshing = false,
                                    stale = true,
                                    error = message,
                                )
                            }
                        }
                    }
                }
            }
    }

    companion object {
        fun factory(repository: AutomationsRepository): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = AutomationsViewModel(repository) as T
            }
    }
}

enum class AutomationAction(
    val label: String,
) {
    RunNow("Run now"),
    Pause("Pause"),
    Resume("Resume"),
}

data class AutomationDetailUiState(
    val ref: String = "",
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val automation: AutomationDto? = null,
    val error: String? = null,
    val runs: List<AutomationRunDto> = emptyList(),
    val runsLoading: Boolean = false,
    val runsMore: Boolean = false,
    val runsPaged: Boolean = false,
    val runsError: String? = null,
    val action: AutomationAction? = null,
    val actionError: String? = null,
    val notice: String? = null,
)

class AutomationDetailViewModel(
    private val repository: AutomationsRepository,
    private val ref: String,
) : ViewModel() {
    private val _uiState = MutableStateFlow(AutomationDetailUiState(ref = ref))
    val uiState: StateFlow<AutomationDetailUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null
    private var actionJob: Job? = null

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
        val hasData = _uiState.value.automation != null
        _uiState.update {
            if (hasData) {
                it.copy(refreshing = true, error = null)
            } else {
                it.copy(loading = true, error = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.getAutomation(ref)) {
                    is Outcome.Err -> {
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                error = outcome.error.displayMessage,
                            )
                        }
                    }
                    is Outcome.Ok -> {
                        val automation = outcome.value
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                error = null,
                                automation = automation,
                                runs = automation.recentRuns(),
                                runsPaged = false,
                                runsError = null,
                            )
                        }
                        fetchRuns(before = null, replace = true)
                    }
                }
            }
    }

    private suspend fun fetchRuns(
        before: Long?,
        replace: Boolean,
    ) {
        _uiState.update { it.copy(runsLoading = true, runsError = null) }
        when (val outcome = repository.runs(ref, before = before)) {
            is Outcome.Ok -> {
                val page = outcome.value
                _uiState.update { current ->
                    val merged =
                        if (replace) {
                            page.runs
                        } else {
                            (current.runs + page.runs).distinctBy { it.id }
                        }
                    current.copy(
                        runs = merged,
                        runsLoading = false,
                        runsMore = page.more,
                        runsPaged = true,
                        runsError = null,
                    )
                }
            }
            is Outcome.Err -> {
                _uiState.update {
                    it.copy(
                        runsLoading = false,
                        runsError = outcome.error.displayMessage,
                    )
                }
            }
        }
    }

    fun loadMoreRuns() {
        val state = _uiState.value
        if (state.runsLoading) return
        if (!state.runsPaged) {
            retryRuns()
            return
        }
        if (!state.runsMore) return
        val before = state.runs.lastOrNull()?.id ?: return
        viewModelScope.launch {
            fetchRuns(before = before, replace = false)
        }
    }

    fun retryRuns() {
        if (_uiState.value.runsLoading) return
        viewModelScope.launch {
            fetchRuns(before = null, replace = true)
        }
    }

    /** Sends one automation action. Screens call this only after the person confirms it. */
    fun perform(action: AutomationAction) {
        val state = _uiState.value
        val automation = state.automation ?: return
        if (state.action != null) return
        _uiState.update { it.copy(action = action, actionError = null, notice = null) }
        actionJob =
            viewModelScope.launch {
                val outcome =
                    when (action) {
                        AutomationAction.RunNow -> repository.runNow(ref)
                        AutomationAction.Pause -> repository.pause(ref, baseRev = automation.rev)
                        AutomationAction.Resume -> repository.resume(ref, baseRev = automation.rev)
                    }
                when (outcome) {
                    is Outcome.Ok -> {
                        _uiState.update {
                            it.copy(
                                action = null,
                                actionError = null,
                                notice = noticeFor(action),
                            )
                        }
                        loadJob?.cancel()
                        loadJob = null
                        load()
                    }
                    is Outcome.Err -> {
                        _uiState.update {
                            it.copy(
                                action = null,
                                actionError = outcome.error.displayMessage,
                            )
                        }
                    }
                }
            }
    }

    private fun noticeFor(action: AutomationAction): String =
        when (action) {
            AutomationAction.RunNow -> "Started. The run shows up below when it finishes."
            AutomationAction.Pause -> "Paused. It won't run until you resume it."
            AutomationAction.Resume -> "Resumed."
        }

    companion object {
        fun factory(
            repository: AutomationsRepository,
            ref: String,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = AutomationDetailViewModel(repository, ref) as T
            }
    }
}
