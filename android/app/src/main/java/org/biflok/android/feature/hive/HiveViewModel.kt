package org.biflok.android.feature.hive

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

enum class HiveFilter(
    val label: String,
) {
    All("All"),
    Working("Working"),
    Pets("Pets"),
    Mine("Mine"),
}

fun filterBees(
    bees: List<HiveBee>,
    filter: HiveFilter,
    currentUsername: String?,
): List<HiveBee> =
    when (filter) {
        HiveFilter.All -> bees
        HiveFilter.Working -> bees.filter { isWorkingState(it.state) }
        HiveFilter.Pets -> bees.filter { it.kind.equals("pet", ignoreCase = true) || it.role.equals("pet", ignoreCase = true) }
        HiveFilter.Mine -> {
            val me = currentUsername?.trim()?.takeIf { it.isNotEmpty() }
            if (me == null) emptyList() else bees.filter { it.ownerPerson.equals(me, ignoreCase = true) }
        }
    }

data class HiveUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val stale: Boolean = false,
    val bees: List<HiveBee> = emptyList(),
    val counts: HiveCounts = HiveCounts(),
    val paused: Boolean = false,
    val filter: HiveFilter = HiveFilter.All,
    val error: String? = null,
    val pausing: Boolean = false,
    val pauseError: String? = null,
    val now: String? = null,
    val isAdmin: Boolean = false,
    val currentUsername: String? = null,
) {
    val visibleBees: List<HiveBee>
        get() = filterBees(bees, filter, currentUsername)
}

class HiveViewModel(
    private val repository: HiveRepository,
    private val isAdmin: Boolean,
    private val currentUsername: String? = null,
) : ViewModel() {
    private val _uiState =
        MutableStateFlow(
            HiveUiState(isAdmin = isAdmin, currentUsername = currentUsername),
        )
    val uiState: StateFlow<HiveUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null

    init {
        load()
    }

    fun refresh() {
        load()
    }

    fun selectFilter(filter: HiveFilter) {
        _uiState.update { it.copy(filter = filter) }
    }

    fun retry() {
        load()
    }

    private fun load() {
        if (loadJob?.isActive == true) return
        val hasData = _uiState.value.bees.isNotEmpty()
        _uiState.update {
            if (hasData) {
                it.copy(refreshing = true, error = null)
            } else {
                it.copy(loading = true, error = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.loadHive(isAdmin)) {
                    is Outcome.Ok -> {
                        val snapshot = outcome.value
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                stale = false,
                                error = null,
                                bees = snapshot.bees,
                                counts = snapshot.counts,
                                paused = snapshot.paused,
                                now = snapshot.now,
                            )
                        }
                    }
                    is Outcome.Err -> {
                        val message = outcome.error.displayMessage
                        _uiState.update { current ->
                            if (current.bees.isEmpty()) {
                                current.copy(
                                    loading = false,
                                    refreshing = false,
                                    error = message,
                                    stale = false,
                                )
                            } else {
                                current.copy(
                                    loading = false,
                                    refreshing = false,
                                    stale = true,
                                    error = null,
                                )
                            }
                        }
                    }
                }
            }
    }

    fun pauseAll(paused: Boolean) {
        if (!isAdmin) return
        if (_uiState.value.pausing) return
        _uiState.update { it.copy(pausing = true, pauseError = null) }
        viewModelScope.launch {
            when (val outcome = repository.setPaused(paused)) {
                is Outcome.Ok -> {
                    _uiState.update { it.copy(paused = outcome.value, pausing = false, pauseError = null) }
                    loadJob?.cancel()
                    loadJob = null
                    load()
                }
                is Outcome.Err -> {
                    _uiState.update { it.copy(pausing = false, pauseError = outcome.error.displayMessage) }
                }
            }
        }
    }

    companion object {
        fun factory(
            repository: HiveRepository,
            isAdmin: Boolean,
            currentUsername: String? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = HiveViewModel(repository, isAdmin, currentUsername) as T
            }
    }
}
