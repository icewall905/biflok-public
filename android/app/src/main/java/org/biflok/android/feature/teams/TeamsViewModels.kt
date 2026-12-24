package org.biflok.android.feature.teams

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

data class TeamsUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val teams: List<TeamDto> = emptyList(),
    val error: String? = null,
)

class TeamsViewModel(
    private val repository: TeamsDataSource,
) : ViewModel() {
    private val _state = MutableStateFlow(TeamsUiState())
    val state: StateFlow<TeamsUiState> = _state.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin

    init {
        load(initial = true)
    }

    fun refresh() {
        load(initial = _state.value.teams.isEmpty())
    }

    fun retry() {
        load(initial = _state.value.teams.isEmpty())
    }

    private fun load(initial: Boolean) {
        val current = _state.value
        if (current.loading && !initial) return
        if (current.refreshing) return
        _state.update {
            if (initial) {
                it.copy(loading = true, refreshing = false, error = null)
            } else {
                it.copy(refreshing = true, error = null)
            }
        }
        viewModelScope.launch {
            when (val result = repository.teams()) {
                is Outcome.Ok -> {
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            teams = result.value.teams,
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

    companion object {
        fun factory(repository: TeamsDataSource): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = TeamsViewModel(repository) as T
            }
    }
}

data class TeamDetailUiState(
    val teamId: String = "",
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val team: TeamDto? = null,
    val history: List<TeamRevisionDto> = emptyList(),
    val historyError: String? = null,
    val error: String? = null,
    val actionError: String? = null,
    val starting: Boolean = false,
    val startedRunId: Long? = null,
)

class TeamDetailViewModel(
    teamId: String,
    private val repository: TeamsDataSource,
) : ViewModel() {
    private val _state = MutableStateFlow(TeamDetailUiState(teamId = teamId))
    val state: StateFlow<TeamDetailUiState> = _state.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin

    private var loadJob: Job? = null
    private var pendingQuestion: String? = null

    init {
        load(initial = true)
    }

    fun refresh() {
        load(initial = _state.value.team == null)
    }

    fun retry() {
        load(initial = _state.value.team == null)
    }

    fun startTeam(question: String) {
        if (_state.value.starting) return
        val cleaned = question.trim()
        val problem =
            when {
                cleaned.isEmpty() -> "Ask the team a question."
                cleaned.length > MAX_TEAM_QUESTION -> "A question can be at most $MAX_TEAM_QUESTION characters."
                else -> null
            }
        if (problem != null) {
            _state.update { it.copy(actionError = problem) }
            return
        }
        pendingQuestion = cleaned
        _state.update { it.copy(starting = true, actionError = null, startedRunId = null) }
        viewModelScope.launch {
            when (val result = repository.start(_state.value.teamId, cleaned)) {
                is Outcome.Ok -> {
                    _state.update {
                        it.copy(
                            starting = false,
                            actionError = null,
                            startedRunId = result.value.teamRunId,
                        )
                    }
                }
                is Outcome.Err -> {
                    _state.update {
                        it.copy(starting = false, actionError = result.error.displayMessage)
                    }
                }
            }
        }
    }

    fun retryAction() {
        pendingQuestion?.let(::startTeam)
    }

    fun consumeStartedRun() {
        _state.update { it.copy(startedRunId = null) }
    }

    fun dismissActionError() {
        _state.update { it.copy(actionError = null) }
    }

    private fun load(initial: Boolean) {
        if (loadJob?.isActive == true) return
        val current = _state.value
        if (!initial && current.refreshing) return
        _state.update {
            if (initial) {
                it.copy(loading = true, refreshing = false, error = null, historyError = null)
            } else {
                it.copy(refreshing = true, error = null, historyError = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                when (val teamResult = repository.team(_state.value.teamId)) {
                    is Outcome.Ok -> {
                        var history = emptyList<TeamRevisionDto>()
                        var historyError: String? = null
                        when (val historyResult = repository.history(_state.value.teamId)) {
                            is Outcome.Ok -> history = historyResult.value.revisions
                            is Outcome.Err -> historyError = historyResult.error.displayMessage
                        }
                        _state.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                team = teamResult.value,
                                history = history,
                                historyError = historyError,
                                error = null,
                            )
                        }
                    }
                    is Outcome.Err -> {
                        _state.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                error = teamResult.error.displayMessage,
                            )
                        }
                    }
                }
            }
    }

    companion object {
        fun factory(
            teamId: String,
            repository: TeamsDataSource,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = TeamDetailViewModel(teamId, repository) as T
            }
    }
}

data class TeamRunUiState(
    val runId: Long = 0,
    val loading: Boolean = true,
    val run: TeamRunDto? = null,
    val team: TeamDto? = null,
    val threadId: Long? = null,
    val posts: List<TeamPostDto> = emptyList(),
    val error: String? = null,
    val actionError: String? = null,
    val transcriptError: String? = null,
    val cancelling: Boolean = false,
)

class TeamRunViewModel(
    private val repository: TeamsDataSource,
    private val runId: Long,
    pollIntervalMillis: Long = TEAM_POLL_INTERVAL_MILLIS,
    private val waitForNextPoll: suspend () -> Unit = { delay(pollIntervalMillis) },
) : ViewModel() {
    private val _state = MutableStateFlow(TeamRunUiState(runId = runId))
    val state: StateFlow<TeamRunUiState> = _state.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin

    private var loadJob: Job? = null
    private var pollJob: Job? = null
    private var screenActive = true
    private var lastActionWasCancel = false
    private var requestedTeamId: String? = null

    init {
        loadInitial()
    }

    fun retry() {
        loadInitial()
    }

    fun retryAction() {
        if (_state.value.cancelling) return
        if (lastActionWasCancel && _state.value.run?.isLive == true) {
            cancelRun()
        } else {
            retry()
        }
    }

    fun onScreenEntered() {
        screenActive = true
        if (_state.value.run?.isLive == true) {
            startPolling()
        }
    }

    fun onScreenLeft() {
        screenActive = false
        pollJob?.cancel()
        pollJob = null
    }

    fun cancelRun() {
        val run = _state.value.run ?: return
        if (!run.isLive || _state.value.cancelling) return
        _state.update { it.copy(cancelling = true, actionError = null) }
        viewModelScope.launch {
            when (val result = repository.cancel(runId)) {
                is Outcome.Ok -> {
                    pollJob?.cancel()
                    pollJob = null
                    lastActionWasCancel = false
                    _state.update { state ->
                        state.copy(
                            cancelling = false,
                            actionError = null,
                            run = state.run?.copy(status = result.value.status) ?: state.run,
                        )
                    }
                }
                is Outcome.Err -> {
                    lastActionWasCancel = true
                    _state.update {
                        it.copy(cancelling = false, actionError = result.error.displayMessage)
                    }
                }
            }
        }
    }

    override fun onCleared() {
        screenActive = false
        pollJob?.cancel()
        pollJob = null
    }

    private fun loadInitial() {
        if (loadJob?.isActive == true) return
        val hadRun = _state.value.run != null
        _state.update {
            it.copy(
                loading = !hadRun,
                error = null,
                actionError = null,
                transcriptError = null,
            )
        }
        loadJob =
            viewModelScope.launch {
                when (val result = repository.run(runId)) {
                    is Outcome.Ok -> {
                        val response = result.value
                        val threadId = response.threadId ?: response.run.threadId
                        var posts = emptyList<TeamPostDto>()
                        var transcriptError: String? = null
                        if (threadId != null) {
                            when (val threadResult = repository.thread(threadId)) {
                                is Outcome.Ok -> posts = threadResult.value.posts
                                is Outcome.Err -> transcriptError = threadResult.error.displayMessage
                            }
                        }
                        _state.update {
                            it.copy(
                                loading = false,
                                run = response.run,
                                threadId = threadId,
                                posts = posts,
                                transcriptError = transcriptError,
                                error = null,
                                actionError = null,
                            )
                        }
                        if (response.run.teamId.isNotBlank()) {
                            loadTeam(response.run.teamId)
                        }
                        if (response.run.isLive) {
                            startPolling()
                        }
                    }
                    is Outcome.Err -> {
                        _state.update {
                            it.copy(
                                loading = false,
                                error = if (it.run == null) result.error.displayMessage else it.error,
                                actionError = if (it.run == null) null else result.error.displayMessage,
                            )
                        }
                    }
                }
            }
    }

    private fun loadTeam(teamId: String) {
        if (_state.value.team?.id == teamId || requestedTeamId == teamId) return
        requestedTeamId = teamId
        viewModelScope.launch {
            when (val result = repository.team(teamId)) {
                is Outcome.Ok -> _state.update { it.copy(team = result.value) }
                is Outcome.Err -> requestedTeamId = null
            }
        }
    }

    private fun startPolling() {
        val run = _state.value.run ?: return
        if (!run.isLive || !screenActive || _state.value.cancelling) return
        if (pollJob?.isActive == true) return
        pollJob =
            viewModelScope.launch {
                while (isActive) {
                    waitForNextPoll()
                    when (val result = repository.run(runId)) {
                        is Outcome.Ok -> {
                            applyRunResponse(result.value)
                            lastActionWasCancel = false
                            if (_state.value.run?.isLive != true) break
                        }
                        is Outcome.Err -> {
                            _state.update { state ->
                                if (state.run == null) {
                                    state.copy(error = result.error.displayMessage)
                                } else {
                                    state.copy(actionError = result.error.displayMessage)
                                }
                            }
                            lastActionWasCancel = false
                            break
                        }
                    }
                }
            }
    }

    private suspend fun applyRunResponse(response: TeamRunResponse) {
        val threadId = response.threadId ?: response.run.threadId
        var posts = emptyList<TeamPostDto>()
        var transcriptError: String? = null
        if (threadId != null) {
            when (val threadResult = repository.thread(threadId)) {
                is Outcome.Ok -> posts = threadResult.value.posts
                is Outcome.Err -> {
                    posts = _state.value.posts
                    transcriptError = threadResult.error.displayMessage
                }
            }
        }
        _state.update {
            it.copy(
                run = response.run,
                threadId = threadId,
                posts = posts,
                transcriptError = transcriptError,
            )
        }
    }

    companion object {
        fun factory(
            repository: TeamsDataSource,
            runId: Long,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = TeamRunViewModel(repository, runId) as T
            }
    }
}
