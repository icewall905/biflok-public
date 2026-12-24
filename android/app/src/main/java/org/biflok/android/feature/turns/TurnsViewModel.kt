package org.biflok.android.feature.turns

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

data class TurnsUiState(
    val loading: Boolean = true,
    val loadingMore: Boolean = false,
    val filter: TurnFilter = TurnFilter.All,
    /** What is in the search field; [search] is what the list below was asked for. */
    val searchText: String = "",
    val search: String = "",
    val scope: TurnSearchScope = TurnSearchScope.Input,
    val turns: List<TurnDto> = emptyList(),
    val hasMore: Boolean = false,
    val error: String? = null,
)

class TurnsViewModel(
    private val repository: TurnsRepository,
) : ViewModel() {
    private val _uiState = MutableStateFlow(TurnsUiState())
    val uiState: StateFlow<TurnsUiState> = _uiState.asStateFlow()

    /** One request at a time: a new filter or a refresh replaces whatever is in flight. */
    private var loadJob: Job? = null

    init {
        refresh()
    }

    fun refresh() {
        load(before = null)
    }

    fun selectFilter(filter: TurnFilter) {
        if (filter == _uiState.value.filter) return
        _uiState.update { it.copy(filter = filter, turns = emptyList(), hasMore = false) }
        refresh()
    }

    fun onSearchTextChange(text: String) {
        _uiState.update { it.copy(searchText = text.take(SEARCH_MAX_LENGTH)) }
    }

    fun submitSearch() {
        search(_uiState.value.searchText.trim(), _uiState.value.scope)
    }

    fun clearSearch() {
        _uiState.update { it.copy(searchText = "") }
        submitSearch()
    }

    fun selectScope(scope: TurnSearchScope) = search(_uiState.value.search, scope)

    private fun search(
        text: String,
        scope: TurnSearchScope,
    ) {
        val state = _uiState.value
        if (text == state.search && scope == state.scope) return
        _uiState.update { it.copy(search = text, scope = scope, turns = emptyList(), hasMore = false) }
        refresh()
    }

    /** Shows a mark or label changed on the turn's own page, without losing the place in the list. */
    fun reload(id: Long) {
        if (_uiState.value.filter == TurnFilter.Marked) return refresh()
        viewModelScope.launch {
            val turn = (repository.turn(id) as? Outcome.Ok)?.value ?: return@launch
            _uiState.update { state ->
                state.copy(
                    turns = state.turns.map { if (it.id == id) it.copy(followup = turn.followup, label = turn.label) else it },
                )
            }
        }
    }

    fun loadMore() {
        val state = _uiState.value
        if (state.loading || state.loadingMore || !state.hasMore) return
        load(before = state.turns.lastOrNull()?.id ?: return)
    }

    private fun load(before: Long?) {
        loadJob?.cancel()
        _uiState.update { it.copy(loading = before == null, loadingMore = before != null, error = null) }
        loadJob =
            viewModelScope.launch {
                val asked = _uiState.value
                val marked = asked.filter == TurnFilter.Marked
                val outcome =
                    if (marked) {
                        repository.marked()
                    } else {
                        repository.load(asked.filter.source, before, asked.search, asked.scope)
                    }
                _uiState.update { state ->
                    val settled = state.copy(loading = false, loadingMore = false)
                    when (outcome) {
                        is Outcome.Ok ->
                            settled.copy(
                                turns =
                                    when {
                                        marked -> outcome.value.filter { it.matches(asked.search, asked.scope) }
                                        before == null -> outcome.value
                                        else -> state.turns + outcome.value
                                    },
                                hasMore = !marked && outcome.value.size == TurnsRepository.PAGE_SIZE,
                            )
                        is Outcome.Err -> settled.copy(error = outcome.error.displayMessage)
                    }
                }
            }
    }

    private fun TurnDto.matches(
        search: String,
        scope: TurnSearchScope,
    ): Boolean = (if (scope == TurnSearchScope.Input) input else output).orEmpty().contains(search, ignoreCase = true)

    companion object {
        /** The server refuses a longer search. */
        private const val SEARCH_MAX_LENGTH = 160

        fun factory(repository: TurnsRepository): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = TurnsViewModel(repository) as T
            }
    }
}
