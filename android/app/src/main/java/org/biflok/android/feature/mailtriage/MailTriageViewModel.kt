package org.biflok.android.feature.mailtriage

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
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

/** What the app says when the server hides a mailbox or an item (06 §6.5, 07 §7.6). */
const val MAIL_TRIAGE_FORBIDDEN_MESSAGE = "You can only see your own mailboxes"

const val MAIL_TRIAGE_OFFLINE_MESSAGE = "You're offline. Reconnect to load your mail triage."

/** 24h | 7d | 30d, the overview's selector. */
val MAIL_TRIAGE_RANGES = listOf("24h", "7d", "30d")

/** The `decision` filter values of 05 §5.1. */
val MAIL_TRIAGE_DECISIONS = listOf("important", "upgraded", "not_important", "deferred", "skipped", "pending")

/** The categories of 04 §4.4. Fixed, so the filter row never loses a chip to an empty result. */
val MAIL_TRIAGE_CATEGORIES =
    listOf(
        "security",
        "financial",
        "work",
        "personal",
        "health",
        "appointment",
        "delivery",
        "infrastructure",
        "marketing",
        "newsletter",
        "social",
        "spam",
        "other",
    )

/** Human words for a blocked load; `null` for every other error, which keeps its own message. */
fun mailTriageErrorText(error: ApiError): String =
    when (error) {
        is ApiError.Forbidden -> MAIL_TRIAGE_FORBIDDEN_MESSAGE
        ApiError.Offline -> MAIL_TRIAGE_OFFLINE_MESSAGE
        else -> error.displayMessage
    }

data class MailTriageOverviewUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val stale: Boolean = false,
    val range: String = "7d",
    val overview: OverviewDto? = null,
    val error: String? = null,
)

class MailTriageOverviewViewModel(
    private val repository: MailTriageRepository,
) : ViewModel() {
    private val _uiState = MutableStateFlow(MailTriageOverviewUiState())
    val uiState: StateFlow<MailTriageOverviewUiState> = _uiState.asStateFlow()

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

    fun selectRange(range: String) {
        if (range == _uiState.value.range) return
        // The old range's numbers must not sit under the new range's label while it loads.
        _uiState.update { it.copy(range = range, overview = null, stale = false) }
        load(force = true)
    }

    private fun load(force: Boolean = false) {
        if (loadJob?.isActive == true && !force) return
        loadJob?.cancel()
        val current = _uiState.value
        val hasData = current.overview != null
        val range = current.range
        _uiState.update {
            if (hasData) {
                it.copy(refreshing = true, error = null)
            } else {
                it.copy(loading = true, refreshing = false, error = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.overview(range = range)) {
                    is Outcome.Ok -> {
                        // A slower answer for an older range must not overwrite the selected one.
                        if (_uiState.value.range != range) return@launch
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                stale = false,
                                error = null,
                                overview = outcome.value,
                            )
                        }
                    }
                    is Outcome.Err -> {
                        if (_uiState.value.range != range) return@launch
                        val message = mailTriageErrorText(outcome.error)
                        _uiState.update { current ->
                            if (current.overview == null) {
                                current.copy(loading = false, refreshing = false, stale = false, error = message)
                            } else {
                                current.copy(loading = false, refreshing = false, stale = true, error = message)
                            }
                        }
                    }
                }
            }
    }

    companion object {
        fun factory(repository: MailTriageRepository): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = MailTriageOverviewViewModel(repository) as T
            }
    }
}

private data class ActivityFilterValues(
    val decision: String?,
    val category: String?,
    val search: String?,
)

data class MailTriageActivityUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val loadingMore: Boolean = false,
    val stale: Boolean = false,
    val items: List<ItemSummaryDto> = emptyList(),
    val nextCursor: String? = null,
    val decision: String? = null,
    val category: String? = null,
    val search: String = "",
    val error: String? = null,
    val loadMoreError: String? = null,
)

class MailTriageActivityViewModel(
    private val repository: MailTriageRepository,
) : ViewModel() {
    private val _uiState = MutableStateFlow(MailTriageActivityUiState())
    val uiState: StateFlow<MailTriageActivityUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null
    private var loadMoreJob: Job? = null
    private var searchJob: Job? = null

    /** Bumped on every filter/search change, so a page for an older query never lands. */
    private var generation = 0
    private var appliedFilters: ActivityFilterValues? = null

    init {
        load()
    }

    fun refresh() {
        load()
    }

    fun retry() {
        load()
    }

    /** Applies a filter set once, when the activity opens with the overview's range and choices. */
    fun applyFilters(
        decision: String?,
        category: String?,
        search: String?,
    ) {
        val filters = ActivityFilterValues(decision?.ifBlank { null }, category?.ifBlank { null }, search.orEmpty())
        if (filters == appliedFilters) return
        appliedFilters = filters
        if (filters == currentFilters()) return
        generation += 1
        _uiState.update {
            it.copy(
                decision = filters.decision,
                category = filters.category,
                search = filters.search.orEmpty(),
                items = emptyList(),
                nextCursor = null,
                stale = false,
            )
        }
        searchJob?.cancel()
        load(force = true)
    }

    private fun currentFilters(): ActivityFilterValues {
        val state = _uiState.value
        return ActivityFilterValues(state.decision, state.category, state.search)
    }

    fun selectDecision(decision: String?) {
        if (decision == _uiState.value.decision) return
        generation += 1
        _uiState.update { it.copy(decision = decision, items = emptyList(), nextCursor = null, stale = false) }
        load(force = true)
    }

    fun selectCategory(category: String?) {
        if (category == _uiState.value.category) return
        generation += 1
        _uiState.update { it.copy(category = category, items = emptyList(), nextCursor = null, stale = false) }
        load(force = true)
    }

    /** Keeps what is typed at once and searches a moment after the person stops typing. */
    fun setSearch(text: String) {
        generation += 1
        _uiState.update { it.copy(search = text, items = emptyList(), nextCursor = null, stale = false) }
        searchJob?.cancel()
        searchJob =
            viewModelScope.launch {
                delay(SEARCH_DEBOUNCE_MILLIS)
                load(force = true)
            }
    }

    fun loadMore() {
        val state = _uiState.value
        // Never page while a newer query is loading or the list is being refreshed.
        if (state.loading || state.refreshing || state.loadingMore) return
        val cursor = state.nextCursor ?: return
        val asked = state
        val askedGeneration = generation
        _uiState.update { it.copy(loadingMore = true, loadMoreError = null) }
        loadMoreJob?.cancel()
        loadMoreJob =
            viewModelScope.launch {
                when (val outcome = fetch(asked, cursor)) {
                    is Outcome.Ok -> {
                        if (generation != askedGeneration || !sameQuery(_uiState.value, asked)) return@launch
                        val page = outcome.value
                        _uiState.update { current ->
                            if (generation != askedGeneration || !sameQuery(current, asked)) {
                                current
                            } else {
                                current.copy(
                                    items = (current.items + page.items).distinctBy { it.id },
                                    nextCursor = page.nextCursor,
                                    loadingMore = false,
                                    loadMoreError = null,
                                )
                            }
                        }
                    }
                    is Outcome.Err -> {
                        if (generation != askedGeneration || !sameQuery(_uiState.value, asked)) return@launch
                        _uiState.update {
                            it.copy(loadingMore = false, loadMoreError = mailTriageErrorText(outcome.error))
                        }
                    }
                }
            }
    }

    fun retryLoadMore() {
        _uiState.update { it.copy(loadMoreError = null) }
        loadMore()
    }

    private fun load(force: Boolean = false) {
        if (loadJob?.isActive == true && !force) return
        loadJob?.cancel()
        // A page for the previous query must not append rows or overwrite the cursor.
        loadMoreJob?.cancel()
        loadMoreJob = null
        val asked = _uiState.value
        val askedGeneration = generation
        val hasData = asked.items.isNotEmpty() && asked.error == null
        _uiState.update {
            if (hasData) {
                it.copy(refreshing = true, loading = false, loadingMore = false, error = null)
            } else {
                it.copy(loading = true, refreshing = false, loadingMore = false, error = null, loadMoreError = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = fetch(asked, cursor = null)) {
                    is Outcome.Ok -> {
                        _uiState.update { current ->
                            if (generation != askedGeneration || !sameQuery(current, asked)) {
                                current
                            } else {
                                current.copy(
                                    loading = false,
                                    refreshing = false,
                                    stale = false,
                                    loadingMore = false,
                                    error = null,
                                    loadMoreError = null,
                                    items = outcome.value.items,
                                    nextCursor = outcome.value.nextCursor,
                                )
                            }
                        }
                    }
                    is Outcome.Err -> {
                        if (generation != askedGeneration || !sameQuery(_uiState.value, asked)) return@launch
                        val message = mailTriageErrorText(outcome.error)
                        _uiState.update { current ->
                            if (current.items.isEmpty()) {
                                current.copy(loading = false, refreshing = false, stale = false, error = message)
                            } else {
                                current.copy(loading = false, refreshing = false, stale = true, error = message)
                            }
                        }
                    }
                }
            }
    }

    private fun sameQuery(
        current: MailTriageActivityUiState,
        asked: MailTriageActivityUiState,
    ): Boolean = current.decision == asked.decision && current.category == asked.category && current.search == asked.search

    private suspend fun fetch(
        asked: MailTriageActivityUiState,
        cursor: String?,
    ): Outcome<ItemsPageDto> =
        repository.items(
            decision = asked.decision,
            category = asked.category,
            query = asked.search.trim().ifBlank { null },
            cursor = cursor,
        )

    companion object {
        const val SEARCH_DEBOUNCE_MILLIS = 300L

        fun factory(repository: MailTriageRepository): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = MailTriageActivityViewModel(repository) as T
            }
    }
}
