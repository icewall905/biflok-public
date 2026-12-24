package org.biflok.android.feature.board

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
import org.biflok.android.feature.messages.MessageEvent
import org.biflok.android.feature.messages.MessageEventSource

internal const val BEES_FORBIDDEN_NOTICE =
    "Bee suggestions aren't available for your account. You can still type @Name to mention a bee."
internal const val BEES_UNAVAILABLE_NOTICE =
    "Bee suggestions are unavailable right now. You can still type @Name to mention a bee."

private fun beesUnavailableNotice(error: ApiError): String =
    if (error is ApiError.Forbidden) BEES_FORBIDDEN_NOTICE else BEES_UNAVAILABLE_NOTICE

data class ForumsUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val index: ForumIndexDto? = null,
    val error: String? = null,
    val unavailable: Boolean = false,
    /** Unread private messages, shown on the board's Messages card. */
    val unreadMessages: Int = 0,
    /** The server has no private messages (an older release), so the card is left out. */
    val messagesUnavailable: Boolean = false,
)

class ForumsViewModel(
    private val repository: BoardDataSource,
    private val events: BoardEventSource? = null,
    private val unreadMessages: (suspend () -> Outcome<Int>)? = null,
    private val messageEvents: MessageEventSource? = null,
) : ViewModel() {
    private val _state = MutableStateFlow(ForumsUiState())
    val state: StateFlow<ForumsUiState> = _state.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin

    init {
        load(initial = true)
    }

    fun refresh() {
        loadUnreadMessages()
        load(initial = _state.value.index == null)
    }

    fun retry() {
        load(initial = _state.value.index == null)
    }

    fun onLiveEvent() {
        load(initial = false)
    }

    fun refreshEvents(): Flow<BoardEvent> = events?.debouncedRefresh() ?: emptyFlow()

    fun messageEvents(): Flow<MessageEvent> = messageEvents?.debouncedRefresh() ?: emptyFlow()

    /** Refreshes the Messages badge; a server without private messages leaves it hidden. */
    fun loadUnreadMessages() {
        val source = unreadMessages ?: return
        viewModelScope.launch {
            when (val result = source()) {
                is Outcome.Ok -> _state.update { it.copy(unreadMessages = result.value, messagesUnavailable = false) }
                is Outcome.Err -> if (result.error == ApiError.NotFound) _state.update { it.copy(messagesUnavailable = true) }
            }
        }
    }

    private fun load(initial: Boolean) {
        if (_state.value.loading && !initial) return
        if (_state.value.refreshing) return
        _state.update {
            if (initial) {
                it.copy(loading = true, refreshing = false, error = null, unavailable = false)
            } else {
                it.copy(refreshing = true, error = null)
            }
        }
        viewModelScope.launch {
            when (val result = repository.forums()) {
                is Outcome.Ok -> {
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            index = result.value,
                            error = null,
                            unavailable = false,
                        )
                    }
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

    companion object {
        fun factory(
            repository: BoardDataSource,
            events: BoardEventSource? = null,
            unreadMessages: (suspend () -> Outcome<Int>)? = null,
            messageEvents: MessageEventSource? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    ForumsViewModel(repository, events, unreadMessages, messageEvents) as T
            }
    }
}

data class ThreadListUiState(
    val forumSlug: String = "",
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val loadingMore: Boolean = false,
    val forum: ForumDto? = null,
    val threads: List<BoardThreadSummaryDto> = emptyList(),
    val more: Boolean = false,
    val forums: List<ForumDto> = emptyList(),
    val bees: List<BoardBeeDto> = emptyList(),
    val creating: Boolean = false,
    val error: String? = null,
    val actionError: String? = null,
    val unavailable: Boolean = false,
    val forumsError: String? = null,
    val beesError: String? = null,
) {
    val beesUnavailable: Boolean get() = beesError != null
}

class ThreadListViewModel(
    forumSlug: String,
    private val repository: BoardDataSource,
    private val events: BoardEventSource? = null,
) : ViewModel() {
    private val _state = MutableStateFlow(ThreadListUiState(forumSlug = forumSlug))
    val state: StateFlow<ThreadListUiState> = _state.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin
    private var extrasLoading = false

    init {
        load(initial = true)
        loadExtras()
    }

    fun refresh() {
        load(initial = _state.value.threads.isEmpty() && _state.value.forum == null)
        loadExtras()
    }

    fun retry() {
        load(initial = true)
        loadExtras()
    }

    fun reload() {
        load(initial = false)
        loadExtras()
    }

    fun onLiveEvent() {
        load(initial = false)
    }

    fun loadMore() {
        val current = _state.value
        if (current.loadingMore || current.loading || !current.more) return
        val before = current.threads.lastOrNull()?.id ?: return
        _state.update { it.copy(loadingMore = true) }
        viewModelScope.launch {
            when (val result = repository.threads(forum = current.forumSlug, before = before)) {
                is Outcome.Ok -> {
                    _state.update { state ->
                        val known = state.threads.map { it.id }.toSet()
                        state.copy(
                            loadingMore = false,
                            threads = state.threads + result.value.threads.filter { it.id !in known },
                            more = result.value.more,
                            forum = result.value.forum ?: state.forum,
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

    fun createThread(
        forum: String,
        topic: String,
        body: String,
        visibility: String = "household",
        onCreated: (Int) -> Unit = {},
    ) {
        if (_state.value.creating) return
        if (body.trim().length > MAX_BOARD_POST) {
            _state.update {
                it.copy(actionError = "A post may be at most $MAX_BOARD_POST characters")
            }
            return
        }
        _state.update { it.copy(creating = true, actionError = null) }
        viewModelScope.launch {
            val result =
                repository.createThread(
                    topic = topic.trim(),
                    body = body.trim(),
                    forum = forum.ifBlank { null },
                    visibility = visibility,
                )
            when (result) {
                is Outcome.Ok -> {
                    _state.update { it.copy(creating = false, actionError = null) }
                    onCreated(result.value.threadId)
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

    fun refreshEvents(): Flow<BoardEvent> = events?.debouncedRefresh() ?: emptyFlow()

    private fun load(initial: Boolean) {
        val current = _state.value
        if (current.refreshing) return
        _state.update {
            if (initial) {
                it.copy(loading = true, refreshing = false, error = null, unavailable = false)
            } else {
                it.copy(refreshing = true, error = null)
            }
        }
        viewModelScope.launch {
            when (val result = repository.threads(forum = current.forumSlug)) {
                is Outcome.Ok -> {
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            forum = result.value.forum ?: it.forum,
                            threads = result.value.threads,
                            more = result.value.more,
                            error = null,
                            unavailable = false,
                        )
                    }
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

    private fun loadExtras() {
        if (extrasLoading) return
        extrasLoading = true
        viewModelScope.launch {
            try {
                when (val result = repository.forums()) {
                    is Outcome.Ok -> {
                        val all = result.value.categories.flatMap { it.forums }
                        _state.update { it.copy(forums = all, forumsError = null) }
                    }
                    is Outcome.Err -> {
                        _state.update { it.copy(forumsError = result.error.displayMessage) }
                    }
                }
                if (!repository.isAdmin) {
                    _state.update { it.copy(bees = emptyList(), beesError = BEES_FORBIDDEN_NOTICE) }
                } else {
                    when (val result = repository.bees()) {
                        is Outcome.Ok -> {
                            _state.update { it.copy(bees = result.value, beesError = null) }
                        }
                        is Outcome.Err -> {
                            _state.update { it.copy(beesError = beesUnavailableNotice(result.error)) }
                        }
                    }
                }
            } finally {
                extrasLoading = false
            }
        }
    }

    companion object {
        fun factory(
            forumSlug: String,
            repository: BoardDataSource,
            events: BoardEventSource? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = ThreadListViewModel(forumSlug, repository, events) as T
            }
    }
}

data class ThreadUiState(
    val threadId: Int = 0,
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val thread: BoardThreadSummaryDto? = null,
    val forum: ForumDto? = null,
    val posts: List<BoardPostDto> = emptyList(),
    val bees: List<BoardBeeDto> = emptyList(),
    val sending: Boolean = false,
    val acting: Boolean = false,
    val error: String? = null,
    val actionError: String? = null,
    val beesError: String? = null,
) {
    val beesUnavailable: Boolean get() = beesError != null
}

class ThreadViewModel(
    threadId: Int,
    private val repository: BoardDataSource,
    private val events: BoardEventSource? = null,
) : ViewModel() {
    private val _state = MutableStateFlow(ThreadUiState(threadId = threadId))
    val state: StateFlow<ThreadUiState> = _state.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin
    private var beesLoading = false

    init {
        load(initial = true)
        loadBees()
    }

    fun refresh() {
        load(initial = _state.value.thread == null)
        loadBees()
    }

    fun retry() {
        load(initial = true)
        loadBees()
    }

    fun onLiveEvent(event: BoardEvent) {
        if (event is BoardEvent.Reset || _state.value.posts.isEmpty()) {
            load(initial = false)
        } else {
            loadNewer()
        }
    }

    fun reply(
        body: String,
        replyTo: Int? = null,
        onSent: () -> Unit = {},
    ) {
        val trimmed = body.trim()
        if (trimmed.isEmpty() || _state.value.sending) return
        if (trimmed.length > MAX_BOARD_POST) {
            _state.update {
                it.copy(actionError = "A post may be at most $MAX_BOARD_POST characters")
            }
            return
        }
        _state.update { it.copy(sending = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.reply(_state.value.threadId, trimmed, replyTo)) {
                is Outcome.Ok -> {
                    _state.update { it.copy(sending = false, actionError = null) }
                    onSent()
                    loadNewer(forceFull = true)
                }
                is Outcome.Err -> {
                    _state.update {
                        it.copy(sending = false, actionError = result.error.displayMessage)
                    }
                }
            }
        }
    }

    fun react(
        postId: Int,
        emoji: String,
        onDone: () -> Unit = {},
    ) {
        if (_state.value.acting) return
        _state.update { it.copy(acting = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.react(postId, emoji)) {
                is Outcome.Ok -> {
                    _state.update { it.copy(acting = false, actionError = null) }
                    onDone()
                    load(initial = false)
                }
                is Outcome.Err -> {
                    _state.update {
                        it.copy(acting = false, actionError = result.error.displayMessage)
                    }
                }
            }
        }
    }

    fun hidePost(
        postId: Int,
        reason: String = "Hidden from the app",
    ) {
        if (_state.value.acting) return
        _state.update { it.copy(acting = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.hidePost(postId, reason)) {
                is Outcome.Ok -> {
                    _state.update { it.copy(acting = false, actionError = null) }
                    load(initial = false)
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

    fun refreshEvents(): Flow<BoardEvent> = events?.debouncedRefresh(_state.value.threadId) ?: emptyFlow()

    private fun loadBees() {
        if (beesLoading) return
        beesLoading = true
        viewModelScope.launch {
            try {
                if (!repository.isAdmin) {
                    _state.update { it.copy(bees = emptyList(), beesError = BEES_FORBIDDEN_NOTICE) }
                } else {
                    when (val result = repository.bees()) {
                        is Outcome.Ok -> {
                            _state.update { it.copy(bees = result.value, beesError = null) }
                        }
                        is Outcome.Err -> {
                            _state.update { it.copy(beesError = beesUnavailableNotice(result.error)) }
                        }
                    }
                }
            } finally {
                beesLoading = false
            }
        }
    }

    private fun load(initial: Boolean) {
        val current = _state.value
        if (current.refreshing) return
        _state.update {
            if (initial) {
                it.copy(loading = true, refreshing = false, error = null)
            } else {
                it.copy(refreshing = true, error = null)
            }
        }
        viewModelScope.launch {
            when (val result = repository.thread(current.threadId)) {
                is Outcome.Ok -> {
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            thread = result.value.thread,
                            forum = result.value.forum,
                            posts = result.value.posts,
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

    private fun loadNewer(forceFull: Boolean = false) {
        val current = _state.value
        val lastId = current.posts.lastOrNull()?.id
        if (forceFull || lastId == null) {
            load(initial = false)
            return
        }
        if (current.refreshing) return
        _state.update { it.copy(refreshing = true) }
        viewModelScope.launch {
            when (val result = repository.thread(current.threadId, sinceId = lastId)) {
                is Outcome.Ok -> {
                    val freshById = result.value.posts.associateBy { it.id }
                    val merged =
                        current.posts.map { post -> freshById[post.id] ?: post } +
                            result.value.posts.filter { post -> current.posts.none { it.id == post.id } }
                    _state.update {
                        it.copy(
                            refreshing = false,
                            thread = result.value.thread,
                            forum = result.value.forum ?: it.forum,
                            posts = merged,
                            error = null,
                        )
                    }
                }
                is Outcome.Err -> {
                    _state.update { it.copy(refreshing = false, error = result.error.displayMessage) }
                }
            }
        }
    }

    companion object {
        fun factory(
            threadId: Int,
            repository: BoardDataSource,
            events: BoardEventSource? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = ThreadViewModel(threadId, repository, events) as T
            }
    }
}
