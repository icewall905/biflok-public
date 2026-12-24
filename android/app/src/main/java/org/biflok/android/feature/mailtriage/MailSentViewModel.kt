package org.biflok.android.feature.mailtriage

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

/** The Sent list (04 §4.4 / §4.6): `GET /mail/sent`, newest first, paged by `before_id`. */
data class MailSentUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val rows: List<SentMailDto> = emptyList(),
    val error: String? = null,
    /** A full page came back, so there may be older rows. */
    val hasMore: Boolean = false,
    val loadingMore: Boolean = false,
    val loadMoreError: String? = null,
    /** The row whose detail (excerpt, instruction) is open. */
    val openId: Long? = null,
)

class MailSentViewModel(
    private val repository: MailTriageRepository,
    private val pageSize: Int = MailTriageApi.DEFAULT_LIMIT,
) : ViewModel() {
    private val _uiState = MutableStateFlow(MailSentUiState())
    val uiState: StateFlow<MailSentUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null

    init {
        load()
    }

    fun refresh() = load()

    fun retry() = load()

    /** Opens a row's detail, or closes it when it is already open. */
    fun toggle(id: Long) {
        _uiState.update { it.copy(openId = if (it.openId == id) null else id) }
    }

    fun loadMore() {
        val state = _uiState.value
        if (!state.hasMore || state.loadingMore || state.loading || state.refreshing) return
        val beforeId = state.rows.lastOrNull()?.id ?: return
        _uiState.update { it.copy(loadingMore = true, loadMoreError = null) }
        viewModelScope.launch {
            when (val outcome = repository.sentMail(limit = pageSize, beforeId = beforeId)) {
                is Outcome.Ok ->
                    _uiState.update { current ->
                        val known = current.rows.map { it.id }.toSet()
                        current.copy(
                            loadingMore = false,
                            rows = current.rows + outcome.value.filter { it.id !in known },
                            hasMore = outcome.value.size >= pageSize,
                        )
                    }
                is Outcome.Err ->
                    _uiState.update {
                        it.copy(loadingMore = false, loadMoreError = mailTriageErrorText(outcome.error))
                    }
            }
        }
    }

    fun retryLoadMore() = loadMore()

    private fun load() {
        loadJob?.cancel()
        _uiState.update {
            if (it.rows.isEmpty()) {
                it.copy(loading = true, error = null)
            } else {
                it.copy(refreshing = true, error = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.sentMail(limit = pageSize)) {
                    is Outcome.Ok ->
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                rows = outcome.value,
                                error = null,
                                hasMore = outcome.value.size >= pageSize,
                                loadMoreError = null,
                            )
                        }
                    is Outcome.Err ->
                        _uiState.update {
                            it.copy(loading = false, refreshing = false, error = mailTriageErrorText(outcome.error))
                        }
                }
            }
    }

    companion object {
        fun factory(repository: MailTriageRepository): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = MailSentViewModel(repository) as T
            }
    }
}
