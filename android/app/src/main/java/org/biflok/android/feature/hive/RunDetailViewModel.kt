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

data class RunDetailUiState(
    val runId: Long,
    val loading: Boolean = true,
    val run: RunDetail? = null,
    val error: String? = null,
)

class RunDetailViewModel(
    private val repository: HiveRepository,
    private val runId: Long,
) : ViewModel() {
    private val _uiState = MutableStateFlow(RunDetailUiState(runId = runId))
    val uiState: StateFlow<RunDetailUiState> = _uiState.asStateFlow()

    init {
        load()
    }

    fun retry() {
        load()
    }

    private fun load() {
        _uiState.update { it.copy(loading = true, error = null) }
        viewModelScope.launch {
            when (val outcome = repository.getRun(runId)) {
                is Outcome.Ok -> {
                    _uiState.update {
                        it.copy(
                            loading = false,
                            run = outcome.value,
                            error = null,
                        )
                    }
                }
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(
                            loading = false,
                            run = null,
                            error = outcome.error.displayMessage,
                        )
                    }
                }
            }
        }
    }

    companion object {
        fun factory(
            repository: HiveRepository,
            runId: Long,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = RunDetailViewModel(repository, runId) as T
            }
    }
}
