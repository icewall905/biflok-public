package org.biflok.android.feature.hive

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

enum class BeeTab(
    val label: String,
) {
    Runs("Runs"),
    Journal("Journal"),
    Automations("Automations"),
    About("About"),
}

data class BeeDetailUiState(
    val beeId: String,
    val bee: Bee? = null,
    val loading: Boolean = true,
    val error: String? = null,
    val selectedTab: BeeTab = BeeTab.Runs,
    val life: BeeLife? = null,
    val lifeLoading: Boolean = false,
    val lifeError: String? = null,
    val lifeLoaded: Boolean = false,
    val runs: List<BeeRun> = emptyList(),
    val runsMore: Boolean = false,
    val runsLoading: Boolean = false,
    val runsLoadingMore: Boolean = false,
    val runsError: String? = null,
    val runsLoaded: Boolean = false,
    val automations: List<AutomationSummary> = emptyList(),
    val automationsLoading: Boolean = false,
    val automationsError: String? = null,
    val automationsLoaded: Boolean = false,
    val history: List<Revision> = emptyList(),
    val historyLoading: Boolean = false,
    val historyError: String? = null,
    val historyLoaded: Boolean = false,
)

class BeeDetailViewModel(
    private val repository: HiveRepository,
    private val beeId: String,
) : ViewModel() {
    private val _uiState = MutableStateFlow(BeeDetailUiState(beeId = beeId))
    val uiState: StateFlow<BeeDetailUiState> = _uiState.asStateFlow()

    init {
        load()
    }

    fun load() {
        _uiState.update { it.copy(loading = true, error = null) }
        viewModelScope.launch {
            when (val outcome = repository.getBee(beeId)) {
                is Outcome.Ok -> {
                    _uiState.update {
                        it.copy(
                            loading = false,
                            error = null,
                            bee = outcome.value,
                        )
                    }
                    refreshLife()
                    refreshActiveTab()
                }
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(
                            loading = false,
                            error = outcome.error.displayMessage,
                        )
                    }
                }
            }
        }
    }

    fun selectTab(tab: BeeTab) {
        _uiState.update { it.copy(selectedTab = tab) }
        viewModelScope.launch {
            refreshActiveTab()
        }
    }

    fun retry() {
        load()
    }

    fun retryTab(tab: BeeTab) {
        viewModelScope.launch {
            when (tab) {
                BeeTab.Runs -> refreshRuns(reset = true)
                BeeTab.Journal -> refreshLife()
                BeeTab.Automations -> refreshAutomations()
                BeeTab.About -> refreshHistory()
            }
        }
    }

    fun loadMoreRuns() {
        val current = _uiState.value
        if (current.runsLoadingMore || !current.runsMore) return
        val before = current.runs.lastOrNull()?.id ?: return
        _uiState.update { it.copy(runsLoadingMore = true) }
        viewModelScope.launch {
            when (val outcome = repository.getBeeRuns(beeId, before = before)) {
                is Outcome.Ok -> {
                    _uiState.update {
                        it.copy(
                            runs = it.runs + outcome.value.runs,
                            runsMore = outcome.value.more,
                            runsLoadingMore = false,
                        )
                    }
                }
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(
                            runsLoadingMore = false,
                            runsError = outcome.error.displayMessage,
                        )
                    }
                }
            }
        }
    }

    private suspend fun refreshActiveTab() {
        when (_uiState.value.selectedTab) {
            BeeTab.Runs -> if (!_uiState.value.runsLoaded) refreshRuns(reset = true)
            BeeTab.Journal -> if (!_uiState.value.lifeLoaded) refreshLife()
            BeeTab.Automations -> if (!_uiState.value.automationsLoaded) refreshAutomations()
            BeeTab.About -> if (!_uiState.value.historyLoaded) refreshHistory()
        }
    }

    private suspend fun refreshLife() {
        _uiState.update { it.copy(lifeLoading = true, lifeError = null) }
        when (val outcome = repository.getBeeLife(beeId)) {
            is Outcome.Ok -> {
                _uiState.update {
                    it.copy(
                        life = outcome.value,
                        lifeLoading = false,
                        lifeError = null,
                        lifeLoaded = true,
                    )
                }
            }
            is Outcome.Err -> {
                _uiState.update {
                    it.copy(
                        lifeLoading = false,
                        lifeError = outcome.error.displayMessage,
                        lifeLoaded = true,
                    )
                }
            }
        }
    }

    private suspend fun refreshRuns(reset: Boolean) {
        if (reset) {
            _uiState.update { it.copy(runsLoading = true, runsError = null) }
        }
        when (val outcome = repository.getBeeRuns(beeId)) {
            is Outcome.Ok -> {
                _uiState.update {
                    it.copy(
                        runs = outcome.value.runs,
                        runsMore = outcome.value.more,
                        runsLoading = false,
                        runsLoadingMore = false,
                        runsError = null,
                        runsLoaded = true,
                    )
                }
            }
            is Outcome.Err -> {
                _uiState.update {
                    it.copy(
                        runsLoading = false,
                        runsError = outcome.error.displayMessage,
                        runsLoaded = true,
                    )
                }
            }
        }
    }

    private suspend fun refreshAutomations() {
        _uiState.update { it.copy(automationsLoading = true, automationsError = null) }
        when (val outcome = repository.getAutomationsForBee(beeId)) {
            is Outcome.Ok -> {
                _uiState.update {
                    it.copy(
                        automations = outcome.value.automations,
                        automationsLoading = false,
                        automationsError = null,
                        automationsLoaded = true,
                    )
                }
            }
            is Outcome.Err -> {
                _uiState.update {
                    it.copy(
                        automationsLoading = false,
                        automationsError = outcome.error.displayMessage,
                        automationsLoaded = true,
                    )
                }
            }
        }
    }

    private suspend fun refreshHistory() {
        _uiState.update { it.copy(historyLoading = true, historyError = null) }
        when (val outcome = repository.getBeeHistory(beeId)) {
            is Outcome.Ok -> {
                _uiState.update {
                    it.copy(
                        history = outcome.value.revisions,
                        historyLoading = false,
                        historyError = null,
                        historyLoaded = true,
                    )
                }
            }
            is Outcome.Err -> {
                _uiState.update {
                    it.copy(
                        historyLoading = false,
                        historyError = outcome.error.displayMessage,
                        historyLoaded = true,
                    )
                }
            }
        }
    }

    companion object {
        fun factory(
            repository: HiveRepository,
            beeId: String,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = BeeDetailViewModel(repository, beeId) as T
            }
    }
}
