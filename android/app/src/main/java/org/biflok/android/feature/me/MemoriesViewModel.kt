package org.biflok.android.feature.me

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.AppContainer
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

enum class MemoryTab(
    val label: String,
    val status: String,
) {
    Active("Active", "active"),
    Pending("Pending", "pending"),
}

data class MemoriesUiState(
    val tab: MemoryTab = MemoryTab.Active,
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val memories: List<MemoryDto> = emptyList(),
    val error: String? = null,
    val action: MemoryAction? = null,
    val actionMemoryId: Long? = null,
    val actionError: String? = null,
    val notice: String? = null,
    val draft: MemoryDraft? = null,
)

/** The "Remember something" sheet: one sentence and what kind of thing it is. */
data class MemoryDraft(
    val content: String = "",
    val category: String = "fact",
    val saving: Boolean = false,
    val error: String? = null,
) {
    val canSave: Boolean get() = content.isNotBlank() && !saving
}

class MemoriesViewModel(
    private val repository: MeDataSource,
) : ViewModel() {
    private val _uiState = MutableStateFlow(MemoriesUiState())
    val uiState: StateFlow<MemoriesUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null

    init {
        loadCurrent()
    }

    fun selectTab(tab: MemoryTab) {
        if (_uiState.value.tab == tab) return
        loadJob?.cancel()
        loadJob = null
        _uiState.update {
            it.copy(
                tab = tab,
                loading = true,
                refreshing = false,
                memories = emptyList(),
                error = null,
                actionError = null,
                notice = null,
            )
        }
        loadCurrent()
    }

    fun refresh() {
        loadCurrent()
    }

    fun retry() {
        loadCurrent()
    }

    private fun loadCurrent() {
        if (loadJob?.isActive == true) return
        val tab = _uiState.value.tab
        val hasData = _uiState.value.memories.isNotEmpty()
        _uiState.update {
            if (hasData) {
                it.copy(refreshing = true, error = null)
            } else {
                it.copy(loading = true, refreshing = false, error = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.listMemories(tab.status)) {
                    is Outcome.Ok -> {
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                memories = outcome.value,
                                error = null,
                            )
                        }
                    }
                    is Outcome.Err -> {
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                error = outcome.error.displayMessage,
                            )
                        }
                    }
                }
            }
    }

    fun approve(memory: MemoryDto) {
        perform(MemoryAction.Approve, memory)
    }

    fun reject(memory: MemoryDto) {
        perform(MemoryAction.Reject, memory)
    }

    fun forget(memory: MemoryDto) {
        perform(MemoryAction.Forget, memory)
    }

    private fun perform(
        action: MemoryAction,
        memory: MemoryDto,
    ) {
        if (_uiState.value.action != null) return
        _uiState.update {
            it.copy(
                action = action,
                actionMemoryId = memory.id,
                actionError = null,
                notice = null,
            )
        }
        viewModelScope.launch {
            when (val outcome = repository.changeMemory(action, memory.id, memory.updatedAt.orEmpty())) {
                is Outcome.Ok -> {
                    _uiState.update { current ->
                        current.copy(
                            action = null,
                            actionMemoryId = null,
                            actionError = null,
                            notice = noticeFor(action),
                            memories = current.memories.filterNot { it.id == memory.id },
                        )
                    }
                    reloadAfterAction()
                }
                is Outcome.Err -> {
                    val conflict = outcome.error is ApiError.Conflict
                    _uiState.update {
                        it.copy(
                            action = null,
                            actionMemoryId = null,
                            actionError = outcome.error.displayMessage,
                        )
                    }
                    if (conflict) {
                        reloadAfterAction()
                    }
                }
            }
        }
    }

    fun openDraft() {
        if (_uiState.value.draft == null) _uiState.update { it.copy(draft = MemoryDraft()) }
    }

    fun closeDraft() {
        _uiState.update { it.copy(draft = null) }
    }

    fun onDraftChange(
        content: String,
        category: String,
    ) {
        _uiState.update { it.copy(draft = it.draft?.copy(content = content, category = category, error = null)) }
    }

    fun saveDraft() {
        val draft = _uiState.value.draft ?: return
        if (!draft.canSave) return
        _uiState.update { it.copy(draft = draft.copy(saving = true, error = null)) }
        viewModelScope.launch {
            when (val outcome = repository.addMemory(draft.category, draft.content)) {
                is Outcome.Ok -> {
                    _uiState.update { it.copy(draft = null, notice = "Remembered.") }
                    reloadAfterAction()
                }
                is Outcome.Err ->
                    _uiState.update {
                        it.copy(draft = it.draft?.copy(saving = false, error = outcome.error.displayMessage))
                    }
            }
        }
    }

    private suspend fun reloadAfterAction() {
        val tab = _uiState.value.tab
        when (val outcome = repository.listMemories(tab.status)) {
            is Outcome.Ok -> {
                _uiState.update {
                    if (it.tab == tab) {
                        it.copy(memories = outcome.value, error = null)
                    } else {
                        it
                    }
                }
            }
            is Outcome.Err -> {
                _uiState.update {
                    if (it.tab == tab) {
                        it.copy(error = outcome.error.displayMessage)
                    } else {
                        it
                    }
                }
            }
        }
    }

    private fun noticeFor(action: MemoryAction): String =
        when (action) {
            MemoryAction.Approve -> "Kept. It is a memory now."
            MemoryAction.Reject -> "Rejected. It stays out of the way."
            MemoryAction.Forget -> "Forgotten."
        }

    companion object {
        fun factory(repository: MeDataSource): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = MemoriesViewModel(repository) as T
            }

        fun factory(container: AppContainer): ViewModelProvider.Factory = factory(MeRepository.fromContainer(container))
    }
}
