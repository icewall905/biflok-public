package org.biflok.android.feature.location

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

data class FindMyUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val loaded: Boolean = false,
    val people: List<FoundPersonDto> = emptyList(),
    val home: HomeZoneDto? = null,
    val error: String? = null,
    /** The person the map is centred on, if one was tapped. */
    val selectedKey: String? = null,
    /** Bumped on every tap, so tapping the same person again re-centres the map. */
    val focusVersion: Int = 0,
)

class FindMyViewModel(
    private val repository: LocationDataSource,
) : ViewModel() {
    private val _uiState = MutableStateFlow(FindMyUiState())
    val uiState: StateFlow<FindMyUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null

    init {
        refresh()
    }

    /** Pull-to-refresh, the refresh button and the screen's 60-second tick. */
    fun refresh() {
        if (loadJob?.isActive == true) return
        _uiState.update {
            if (it.loaded) it.copy(refreshing = true, error = null) else it.copy(loading = true, error = null)
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.find()) {
                    is Outcome.Ok ->
                        _uiState.update { state ->
                            val people = outcome.value.people
                            state.copy(
                                loading = false,
                                refreshing = false,
                                loaded = true,
                                people = people,
                                home = outcome.value.home,
                                error = null,
                                selectedKey = state.selectedKey?.takeIf { key -> people.any { it.key == key } },
                            )
                        }
                    is Outcome.Err ->
                        _uiState.update {
                            it.copy(loading = false, refreshing = false, error = outcome.error.displayMessage)
                        }
                }
            }
    }

    /** Tests: waits for the load in flight, so none outlives the test's main dispatcher. */
    internal suspend fun awaitIdle() {
        loadJob?.join()
    }

    fun select(key: String) {
        _uiState.update { it.copy(selectedKey = key, focusVersion = it.focusVersion + 1) }
    }

    companion object {
        fun factory(repository: LocationDataSource): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = FindMyViewModel(repository) as T
            }
    }
}
