package org.biflok.android.feature.messages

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
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

data class InboxUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val loadingMore: Boolean = false,
    val conversations: List<ConversationSummaryDto> = emptyList(),
    val more: Boolean = false,
    val unread: Int = 0,
    val viewer: ViewerDto? = null,
    val error: String? = null,
    val unavailable: Boolean = false,
    val members: List<ConversationMemberDto> = emptyList(),
    val membersError: String? = null,
    val sending: Boolean = false,
    val actionError: String? = null,
)

class InboxViewModel(
    private val repository: MessagesDataSource,
    private val events: MessageEventSource? = null,
) : ViewModel() {
    private val _state = MutableStateFlow(InboxUiState())
    val state: StateFlow<InboxUiState> = _state.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin
    private var membersLoading = false

    init {
        load(initial = true)
    }

    fun refresh() = load(initial = false)

    fun retry() = load(initial = true)

    fun onLiveEvent() = load(initial = false)

    fun refreshEvents(): Flow<MessageEvent> = events?.debouncedRefresh() ?: emptyFlow()

    private fun load(initial: Boolean) {
        if (_state.value.refreshing || (_state.value.loading && !initial)) return
        _state.update {
            if (initial) it.copy(loading = true, error = null, unavailable = false) else it.copy(refreshing = true, error = null)
        }
        viewModelScope.launch {
            when (val result = repository.conversations()) {
                is Outcome.Ok ->
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            conversations = result.value.conversations,
                            more = result.value.more,
                            unread = result.value.unread,
                            viewer = result.value.viewer ?: it.viewer,
                            error = null,
                            unavailable = false,
                        )
                    }
                is Outcome.Err -> {
                    val missing = result.error == ApiError.NotFound
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            error = if (missing) null else result.error.displayMessage,
                            unavailable = missing,
                        )
                    }
                }
            }
        }
    }

    fun loadMore() {
        val current = _state.value
        val last = current.conversations.lastOrNull() ?: return
        if (!current.more || current.loadingMore) return
        _state.update { it.copy(loadingMore = true) }
        viewModelScope.launch {
            when (val result = repository.conversations(before = last.id)) {
                is Outcome.Ok ->
                    _state.update { state ->
                        val known = state.conversations.map { it.id }.toSet()
                        state.copy(
                            loadingMore = false,
                            conversations = state.conversations + result.value.conversations.filter { it.id !in known },
                            more = result.value.more,
                        )
                    }
                is Outcome.Err -> _state.update { it.copy(loadingMore = false, error = result.error.displayMessage) }
            }
        }
    }

    /** Loads the people and agents one can write to, once, when the composer opens. */
    fun loadMembers() {
        if (membersLoading || _state.value.members.isNotEmpty()) return
        membersLoading = true
        viewModelScope.launch {
            when (val result = repository.members()) {
                is Outcome.Ok -> _state.update { it.copy(members = result.value, membersError = null) }
                is Outcome.Err -> _state.update { it.copy(membersError = result.error.displayMessage) }
            }
            membersLoading = false
        }
    }

    fun start(
        to: List<ConversationMemberDto>,
        subject: String,
        body: String,
        onStarted: (Int) -> Unit,
    ) {
        if (_state.value.sending) return
        if (to.isEmpty()) {
            _state.update { it.copy(actionError = "Choose who to write to.") }
            return
        }
        if (body.isBlank()) {
            _state.update { it.copy(actionError = "Write a message first.") }
            return
        }
        _state.update { it.copy(sending = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.start(to.map { it.recipientKey() }, subject.trim(), body.trim())) {
                is Outcome.Ok -> {
                    _state.update { it.copy(sending = false) }
                    onStarted(result.value.conversationId)
                    load(initial = false)
                }
                is Outcome.Err -> _state.update { it.copy(sending = false, actionError = result.error.displayMessage) }
            }
        }
    }

    fun dismissActionError() = _state.update { it.copy(actionError = null) }

    companion object {
        fun factory(
            repository: MessagesDataSource,
            events: MessageEventSource? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = InboxViewModel(repository, events) as T
            }
    }
}

data class ConversationUiState(
    val conversationId: Int = 0,
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val detail: ConversationDetailDto? = null,
    val error: String? = null,
    val notFound: Boolean = false,
    val sending: Boolean = false,
    val leaving: Boolean = false,
    val left: Boolean = false,
    val actionError: String? = null,
) {
    val canWrite: Boolean get() = !left && canWrite(detail)
}

class ConversationViewModel(
    conversationId: Int,
    private val repository: MessagesDataSource,
    private val events: MessageEventSource? = null,
) : ViewModel() {
    private val _state = MutableStateFlow(ConversationUiState(conversationId = conversationId))
    val state: StateFlow<ConversationUiState> = _state.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin

    init {
        load(initial = true)
    }

    fun refresh() = load(initial = false)

    fun retry() = load(initial = true)

    fun onLiveEvent() = load(initial = false)

    fun refreshEvents(): Flow<MessageEvent> = events?.debouncedRefresh(_state.value.conversationId) ?: emptyFlow()

    private fun load(initial: Boolean) {
        if (_state.value.refreshing || (_state.value.loading && !initial)) return
        _state.update { if (initial) it.copy(loading = true, error = null) else it.copy(refreshing = true, error = null) }
        viewModelScope.launch {
            // Reading the conversation marks it read for a member, so the inbox badge follows.
            when (val result = repository.conversation(_state.value.conversationId)) {
                is Outcome.Ok ->
                    _state.update { it.copy(loading = false, refreshing = false, detail = result.value, error = null) }
                is Outcome.Err -> {
                    val gone = result.error == ApiError.NotFound || result.error is ApiError.Forbidden
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            notFound = gone && it.detail == null,
                            error = if (gone && it.detail == null) null else result.error.displayMessage,
                        )
                    }
                }
            }
        }
    }

    fun send(
        body: String,
        onSent: () -> Unit,
    ) {
        val text = body.trim()
        if (text.isEmpty() || _state.value.sending) return
        _state.update { it.copy(sending = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.send(_state.value.conversationId, text)) {
                is Outcome.Ok -> {
                    _state.update { it.copy(sending = false) }
                    onSent()
                    load(initial = false)
                }
                is Outcome.Err -> _state.update { it.copy(sending = false, actionError = result.error.displayMessage) }
            }
        }
    }

    fun leave(onLeft: () -> Unit) {
        if (_state.value.leaving) return
        _state.update { it.copy(leaving = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.leave(_state.value.conversationId)) {
                is Outcome.Ok -> {
                    _state.update { it.copy(leaving = false, left = true) }
                    onLeft()
                }
                is Outcome.Err -> _state.update { it.copy(leaving = false, actionError = result.error.displayMessage) }
            }
        }
    }

    fun dismissActionError() = _state.update { it.copy(actionError = null) }

    companion object {
        fun factory(
            conversationId: Int,
            repository: MessagesDataSource,
            events: MessageEventSource? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    ConversationViewModel(conversationId, repository, events) as T
            }
    }
}
