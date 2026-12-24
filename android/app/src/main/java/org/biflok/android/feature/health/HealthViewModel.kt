package org.biflok.android.feature.health

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

const val MAX_HEALTH_IMAGES = 4
const val MAX_HEALTH_INPUT = 4000
const val HEALTH_IMAGE_PROMPT = "What is in this picture?"

/** Human label for a snake_case routine, finding or connector key. */
fun healthLabel(raw: String): String =
    raw.replace('_', ' ').trim().replaceFirstChar { if (it.isLowerCase()) it.titlecase() else it.toString() }

internal fun JsonObject.string(name: String): String? = (this[name] as? JsonPrimitive)?.contentOrNull

private class HealthViewModelFactory(
    private val create: () -> ViewModel,
) : ViewModelProvider.Factory {
    @Suppress("UNCHECKED_CAST")
    override fun <T : ViewModel> create(modelClass: Class<T>): T = create() as T
}

data class HealthChatTurn(
    val at: String?,
    val text: String,
)

data class HealthOverviewUiState(
    val loading: Boolean = true,
    val error: String? = null,
    val overview: HealthOverviewDto? = null,
    val routines: Map<String, HealthRoutineDto> = emptyMap(),
    val messages: List<HealthChatTurn> = emptyList(),
    val dryRun: Boolean = false,
    val running: String? = null,
    val runMessage: String? = null,
)

class HealthOverviewViewModel(
    private val repository: HealthRepository,
) : ViewModel() {
    private val _uiState = MutableStateFlow(HealthOverviewUiState())
    val uiState: StateFlow<HealthOverviewUiState> = _uiState.asStateFlow()
    private var loadJob: Job? = null

    init {
        refresh()
    }

    fun refresh() {
        loadJob?.cancel()
        _uiState.update { it.copy(loading = true, error = null) }
        loadJob =
            viewModelScope.launch {
                when (val result = repository.overview()) {
                    is Outcome.Err -> _uiState.update { it.copy(loading = false, error = result.error.displayMessage) }
                    is Outcome.Ok -> {
                        val routines = (repository.routines() as? Outcome.Ok)?.value.orEmpty().associateBy { it.routine }
                        val entries = (repository.activity(limit = 50) as? Outcome.Ok)?.value?.entries.orEmpty()
                        _uiState.update {
                            it.copy(
                                loading = false,
                                error = null,
                                overview = result.value,
                                routines = routines,
                                messages = entries.mapNotNull(::haleTurn).take(5),
                            )
                        }
                    }
                }
            }
    }

    fun setDryRun(dryRun: Boolean) = _uiState.update { it.copy(dryRun = dryRun) }

    fun runRoutine(routine: String) {
        if (_uiState.value.running != null) return
        val dryRun = _uiState.value.dryRun
        _uiState.update { it.copy(running = routine, runMessage = null) }
        viewModelScope.launch {
            _uiState.update {
                when (val result = repository.runRoutine(routine, dryRun)) {
                    is Outcome.Ok -> {
                        val status = result.value.string("status") ?: "ran"
                        val preview = result.value.string("preview_md")?.takeIf { text -> text.isNotBlank() }
                        it.copy(running = null, runMessage = preview ?: "${healthLabel(routine)}: $status")
                    }
                    is Outcome.Err -> it.copy(running = null, runMessage = result.error.displayMessage)
                }
            }
        }
    }

    companion object {
        fun factory(repository: HealthRepository): ViewModelProvider.Factory =
            HealthViewModelFactory { HealthOverviewViewModel(repository) }
    }
}

private fun haleTurn(entry: JsonObject): HealthChatTurn? {
    if (entry.string("kind") != "chat_turn") return null
    val turn = entry["turn"] as? JsonObject ?: return null
    val reply = turn.string("reply_text")?.trim().orEmpty()
    if (reply.isEmpty()) return null
    return HealthChatTurn(turn.string("sent_at") ?: entry.string("at"), reply)
}

data class HealthChatMessage(
    val id: Long,
    val fromUser: Boolean,
    val text: String,
    val images: List<String> = emptyList(),
)

data class HealthChatUiState(
    val messages: List<HealthChatMessage> = emptyList(),
    val input: String = "",
    val pendingImages: List<String> = emptyList(),
    val streaming: Boolean = false,
    val error: String? = null,
)

class HealthChatViewModel(
    private val repository: HealthRepository,
) : ViewModel() {
    private val _uiState = MutableStateFlow(HealthChatUiState())
    val uiState: StateFlow<HealthChatUiState> = _uiState.asStateFlow()
    private var nextId = 1L

    fun onInputChange(value: String) {
        if (!_uiState.value.streaming) _uiState.update { it.copy(input = value.take(MAX_HEALTH_INPUT)) }
    }

    fun addPhoto(dataUrl: String) {
        _uiState.update { state ->
            when {
                state.streaming -> state
                state.pendingImages.size >= MAX_HEALTH_IMAGES ->
                    state.copy(error = "Up to $MAX_HEALTH_IMAGES pictures a message.")
                else -> state.copy(pendingImages = state.pendingImages + dataUrl, error = null)
            }
        }
    }

    fun onPhotoError(message: String) = _uiState.update { it.copy(error = message) }

    fun removePhoto(index: Int) {
        if (_uiState.value.streaming) return
        _uiState.update { state ->
            if (index in state.pendingImages.indices) {
                state.copy(pendingImages = state.pendingImages.filterIndexed { at, _ -> at != index })
            } else {
                state
            }
        }
    }

    fun send() {
        val state = _uiState.value
        if (state.streaming) return
        val images = state.pendingImages.take(MAX_HEALTH_IMAGES)
        val text = state.input.trim().ifEmpty { if (images.isEmpty()) return else HEALTH_IMAGE_PROMPT }
        _uiState.update {
            it.copy(input = "", pendingImages = emptyList(), streaming = true, error = null)
        }
        val userId = nextId++
        val assistantId = nextId++
        viewModelScope.launch {
            val accumulated = StringBuilder()
            try {
                _uiState.update {
                    it.copy(
                        messages =
                            it.messages + HealthChatMessage(userId, true, text, images) +
                                HealthChatMessage(assistantId, false, ""),
                    )
                }
                var completed = false
                repository.streamChat(text, images).collect { event ->
                    when (event) {
                        is HealthChatEvent.Delta ->
                            if (event.phase != "progress") {
                                accumulated.append(event.text)
                                val content = accumulated.toString()
                                _uiState.update { s ->
                                    s.copy(messages = s.messages.map { if (it.id == assistantId) it.copy(text = content) else it })
                                }
                            }
                        is HealthChatEvent.Done -> {
                            completed = true
                            val trimmed = accumulated.toString().trim()
                            _uiState.update { s ->
                                val messages =
                                    if (trimmed.isEmpty()) {
                                        s.messages.filterNot { it.id == assistantId }
                                    } else {
                                        s.messages.map { if (it.id == assistantId) it.copy(text = trimmed) else it }
                                    }
                                s.copy(messages = messages, streaming = false, error = null)
                            }
                        }
                        is HealthChatEvent.Error -> error(event.message)
                    }
                }
                if (!completed) error("The chat stream ended early.")
            } catch (cancel: CancellationException) {
                restoreTurn(userId, assistantId, text, images, null)
                throw cancel
            } catch (failure: Exception) {
                val message =
                    when (failure) {
                        is HealthStreamException -> failure.error.displayMessage
                        else -> failure.message?.takeIf { it.isNotBlank() } ?: ApiError.FALLBACK_MESSAGE
                    }
                restoreTurn(userId, assistantId, text, images, message)
            }
        }
    }

    private fun restoreTurn(
        userId: Long,
        assistantId: Long,
        text: String,
        images: List<String>,
        message: String?,
    ) {
        _uiState.update { state ->
            state.copy(
                messages = state.messages.filterNot { it.id == userId || it.id == assistantId },
                streaming = false,
                input = text,
                pendingImages = images,
                error = message,
            )
        }
    }

    companion object {
        fun factory(repository: HealthRepository): ViewModelProvider.Factory = HealthViewModelFactory { HealthChatViewModel(repository) }
    }
}
