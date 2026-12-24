package org.biflok.android.feature.pets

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

data class PetsUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val pets: List<PetSummaryDto> = emptyList(),
    val error: String? = null,
)

class PetsViewModel(
    private val repository: PetsDataSource,
) : ViewModel() {
    private val _uiState = MutableStateFlow(PetsUiState())
    val uiState: StateFlow<PetsUiState> = _uiState.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin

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

    private fun load() {
        if (loadJob?.isActive == true) return
        val hasData = _uiState.value.pets.isNotEmpty()
        _uiState.update {
            if (hasData) {
                it.copy(refreshing = true, error = null)
            } else {
                it.copy(loading = true, refreshing = false, error = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.listPets()) {
                    is Outcome.Ok -> {
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                pets = outcome.value,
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

    companion object {
        fun factory(repository: PetsDataSource): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = PetsViewModel(repository) as T
            }
    }
}

data class PetDetailUiState(
    val petId: String,
    val loading: Boolean = true,
    val pet: PetDto? = null,
    val error: String? = null,
    val messages: List<PetChatMessage> = emptyList(),
    val composerText: String = "",
    val sending: Boolean = false,
    val chatError: String? = null,
    val canRetryChat: Boolean = false,
    val conversationId: String? = null,
)

class PetDetailViewModel(
    private val repository: PetsDataSource,
    private val petId: String,
) : ViewModel() {
    private val _uiState = MutableStateFlow(PetDetailUiState(petId = petId))
    val uiState: StateFlow<PetDetailUiState> = _uiState.asStateFlow()
    val serverOrigin: String get() = repository.serverOrigin

    private var nextMessageId = 1L
    private var failedChatText: String? = null

    init {
        load()
    }

    fun retry() {
        load()
    }

    fun onComposerChange(value: String) {
        if (_uiState.value.sending) return
        _uiState.update { it.copy(composerText = value.take(MAX_PET_CHAT_CHARS)) }
    }

    fun send() {
        val state = _uiState.value
        if (state.sending || state.loading) return
        val text = state.composerText.trim()
        if (text.isEmpty()) return
        failedChatText = null
        startTurn(text)
    }

    fun retryChat() {
        val state = _uiState.value
        if (state.sending || state.loading) return
        val text = failedChatText?.takeIf { it.isNotBlank() } ?: state.composerText.trim()
        if (text.isEmpty()) return
        startTurn(text)
    }

    private fun load() {
        _uiState.update { it.copy(loading = true, error = null) }
        viewModelScope.launch {
            when (val outcome = repository.getPet(petId)) {
                is Outcome.Ok -> {
                    _uiState.update {
                        it.copy(
                            loading = false,
                            error = null,
                            pet = outcome.value,
                        )
                    }
                }
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(
                            loading = false,
                            error = outcome.error.displayMessage,
                        )
                    }
                }
            }
        }
    }

    private fun startTurn(text: String) {
        val optimisticId = nextMessageId++
        failedChatText = null
        _uiState.update { state ->
            state.copy(
                sending = true,
                composerText = "",
                chatError = null,
                canRetryChat = false,
                messages = state.messages + PetChatMessage(optimisticId, fromUser = true, text = text),
            )
        }
        sendToServer(text, optimisticId)
    }

    private fun sendToServer(
        text: String,
        optimisticId: Long,
    ) {
        viewModelScope.launch {
            val conversationId = _uiState.value.conversationId
            when (val outcome = repository.chat(petId, text, conversationId)) {
                is Outcome.Ok -> applyChatSuccess(outcome.value, conversationId)
                is Outcome.Err -> applyChatError(outcome.error.displayMessage, optimisticId, text)
            }
        }
    }

    private fun applyChatSuccess(
        response: PetChatResponse,
        previousConversation: String?,
    ) {
        val reply = response.reply.trim()
        val nextConversation =
            response.conversationId.trim().takeIf { it.isNotEmpty() } ?: previousConversation
        _uiState.update { state ->
            if (reply.isEmpty()) {
                state.copy(
                    sending = false,
                    conversationId = nextConversation,
                    chatError = EMPTY_PET_REPLY_MESSAGE,
                    canRetryChat = false,
                )
            } else {
                state.copy(
                    sending = false,
                    conversationId = nextConversation,
                    chatError = null,
                    canRetryChat = false,
                    messages =
                        state.messages +
                            PetChatMessage(
                                id = nextMessageId++,
                                fromUser = false,
                                text = reply,
                            ),
                )
            }
        }
    }

    private fun applyChatError(
        message: String,
        optimisticId: Long,
        text: String,
    ) {
        failedChatText = text
        _uiState.update { state ->
            state.copy(
                sending = false,
                composerText = text,
                chatError = message,
                canRetryChat = true,
                messages = state.messages.filterNot { it.id == optimisticId },
            )
        }
    }

    companion object {
        fun factory(
            repository: PetsDataSource,
            petId: String,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = PetDetailViewModel(repository, petId) as T
            }
    }
}
