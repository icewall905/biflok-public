package org.biflok.android.feature.chat

import android.content.Context
import android.net.Uri
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.biflok.android.core.AppContainer
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import java.io.File
import java.time.Instant
import java.time.OffsetDateTime
import java.util.UUID

/** The channel the app's own turns arrive on; those are already in the local cache. */
private const val TYPED_HERE = "console"

/** A server message as a thread message, or null when its time cannot be read. */
internal fun ServerChatMessage.toChatMessage(): ChatMessage? {
    val sentAt =
        runCatching { OffsetDateTime.parse(at).toInstant().toEpochMilli() }.getOrNull() ?: return null
    val assistant = role == "assistant"
    return ChatMessage(
        // Negative ids never collide with Room's: one per turn and side.
        id = -(turn * 2 + if (assistant) 1 else 0) - 1,
        role = if (assistant) ChatRole.Assistant else ChatRole.User,
        content = content,
        sentAt = sentAt,
        channel = channel,
    )
}

/** [messages] with the voice and other-channel turns of [thread] they lack, in time order. */
internal fun mergeVoiceTurns(
    messages: List<ChatMessage>,
    thread: ServerChatThread,
): List<ChatMessage> {
    val shown = messages.mapTo(HashSet()) { it.id }
    val added =
        thread.messages
            .filter { it.channel != TYPED_HERE }
            .mapNotNull { it.toChatMessage() }
            .filter { it.id !in shown }
    if (added.isEmpty()) return messages
    return (messages + added).sortedBy { it.sentAt ?: Long.MAX_VALUE }
}

class ChatViewModel(
    private val gateway: ChatGateway,
    private val store: ChatStore,
    private val recorder: VoiceRecorder,
    private val player: ReplyPlayer,
    private val photoLoader: suspend (Uri) -> Result<DownscaledPhoto>,
    private val clock: () -> Long = System::currentTimeMillis,
    private val newId: () -> String = { UUID.randomUUID().toString() },
) : ViewModel() {
    private data class PendingTurn(
        val text: String,
        val images: List<String>,
    )

    private class TurnFailure(
        message: String,
    ) : Exception(message)

    private val _uiState = MutableStateFlow(ChatUiState(threadId = newId()))
    val uiState: StateFlow<ChatUiState> = _uiState.asStateFlow()

    private var sendJob: Job? = null
    private var failedTurn: PendingTurn? = null

    /** When the thread on screen began; voice turns from before it belong to an older chat. */
    private var threadStartedAt: Long? = null
    private var historyJob: Job? = null

    /** The recording on now was started by [listen]: it ends by itself and is sent. */
    private var handsFree = false

    /** Counts recordings, so one that ends late cannot end the next. */
    private var recordingId = 0

    /** The turn on its way was spoken to the assistant, so its reply is read aloud. */
    private var speakReply = false
    private var speechJob: Job? = null

    /** The chat was left since the last [listen]; what was said is still sent, but answered silently. */
    private var hidden = false

    init {
        viewModelScope.launch { restoreConversation() }
    }

    private suspend fun restoreConversation() {
        val stored =
            try {
                store.restoreLastConversation()
            } catch (_: Exception) {
                null
            }
        threadStartedAt = stored?.createdAt
        _uiState.update { state ->
            if (stored == null) {
                state.copy(loading = false)
            } else {
                state.copy(
                    loading = false,
                    threadId = stored.threadId,
                    conversationId = stored.conversationId,
                    messages =
                        stored.messages.map { message ->
                            ChatMessage(
                                id = message.id,
                                role =
                                    if (message.role == "assistant") {
                                        ChatRole.Assistant
                                    } else {
                                        ChatRole.User
                                    },
                                content = message.content,
                                images = message.images,
                                traceId = message.traceId,
                                sentAt = message.createdAt,
                            )
                        },
                )
            }
        }
        refreshVoiceTurns()
    }

    /**
     * Read the person's own thread back from the server and add what Home Assistant heard from
     * them by voice, in the order it was said. Turns typed in this app are already in the cache.
     */
    fun refreshVoiceTurns() {
        if (_uiState.value.loading || historyJob?.isActive == true) return
        val since = threadStartedAt?.let { Instant.ofEpochMilli(it).toString() }
        historyJob =
            viewModelScope.launch {
                val thread =
                    try {
                        gateway.history(since)
                    } catch (error: CancellationException) {
                        throw error
                    } catch (_: Exception) {
                        null
                    }
                if (thread is Outcome.Ok) {
                    _uiState.update { it.copy(messages = mergeVoiceTurns(it.messages, thread.value)) }
                }
            }
    }

    fun onComposerChange(value: String) {
        if (_uiState.value.streaming) return
        _uiState.update { it.copy(composerText = value.take(MAX_CHAT_COMPOSER_CHARS)) }
    }

    fun send() {
        val state = _uiState.value
        if (turnBlocked(state)) return
        if (state.composerText.isBlank() && state.pendingImages.isEmpty()) return
        startTurn(PendingTurn(text = state.composerText, images = state.pendingImages))
    }

    fun stop() {
        if (!_uiState.value.streaming) return
        sendJob?.cancel()
    }

    fun retry() {
        val turn = failedTurn ?: return
        val state = _uiState.value
        if (turnBlocked(state)) return
        startTurn(turn)
    }

    private fun turnBlocked(state: ChatUiState): Boolean =
        state.streaming ||
            state.loading ||
            state.recording ||
            state.transcribing ||
            state.photoBusy

    fun newChat() {
        val state = _uiState.value
        if (state.streaming || state.loading) return
        val threadId = newId()
        stopSpeaking()
        failedTurn = null
        historyJob?.cancel()
        threadStartedAt = clock()
        _uiState.update {
            it.copy(
                loading = true,
                messages = emptyList(),
                progressUpdates = emptyList(),
                error = null,
                canRetry = false,
                silentNote = false,
            )
        }
        viewModelScope.launch {
            try {
                store.clearAll()
            } catch (_: Exception) {
                // A cache that cannot be cleared must not block starting a new chat.
            }
            _uiState.update {
                it.copy(
                    loading = false,
                    threadId = threadId,
                    conversationId = null,
                    messages = emptyList(),
                )
            }
        }
    }

    fun onPhotoSelected(uri: Uri) {
        val state = _uiState.value
        if (state.streaming || state.photoBusy) return
        if (state.pendingImages.size >= MAX_CHAT_PHOTOS) {
            _uiState.update { it.copy(photoError = "Up to $MAX_CHAT_PHOTOS pictures a message.") }
            return
        }
        _uiState.update { it.copy(photoBusy = true, photoError = null) }
        viewModelScope.launch {
            val result =
                try {
                    photoLoader(uri)
                } catch (error: CancellationException) {
                    throw error
                } catch (error: Exception) {
                    Result.failure(error)
                }
            result.fold(
                onSuccess = { photo ->
                    _uiState.update { current ->
                        if (current.streaming || current.pendingImages.size >= MAX_CHAT_PHOTOS) {
                            current.copy(photoBusy = false)
                        } else {
                            current.copy(
                                pendingImages = current.pendingImages + photo.dataUrl,
                                photoBusy = false,
                                photoError = null,
                            )
                        }
                    }
                },
                onFailure = { error ->
                    _uiState.update {
                        it.copy(
                            photoBusy = false,
                            photoError =
                                error.message?.takeIf { message -> message.isNotBlank() }
                                    ?: "That picture could not be attached.",
                        )
                    }
                },
            )
        }
    }

    fun removePhoto(index: Int) {
        if (_uiState.value.streaming) return
        _uiState.update { state ->
            if (index !in state.pendingImages.indices) {
                state
            } else {
                state.copy(pendingImages = state.pendingImages.filterIndexed { at, _ -> at != index })
            }
        }
    }

    fun onMicPermissionDenied() {
        _uiState.update { it.copy(micError = MIC_PERMISSION_MESSAGE) }
    }

    /**
     * Answers Android's call for its assistant: record until the person stops talking, send what
     * they said and read the reply aloud. A message being written stays in the composer.
     */
    fun listen() {
        hidden = false
        stopSpeaking()
        if (turnBlocked(_uiState.value)) return
        startRecording(handsFree = true)
    }

    fun stopSpeaking() {
        speakReply = false
        speechJob?.cancel()
        speechJob = null
        _uiState.update { it.copy(speaking = false) }
    }

    /** The chat left the screen: nothing keeps listening on its own or talks from the background. */
    fun onHidden() {
        hidden = true
        stopSpeaking()
        if (handsFree && _uiState.value.recording) cancelRecording(null)
    }

    private fun cancelRecording(message: String?) {
        handsFree = false
        recorder.cancel()
        _uiState.update { it.copy(recording = false, micError = message) }
    }

    private fun onSpeechOver(
        id: Int,
        heardSpeech: Boolean,
    ) {
        if (id != recordingId || !handsFree || !_uiState.value.recording) return
        if (heardSpeech) stopRecording() else cancelRecording(NO_SPEECH_MESSAGE)
    }

    private fun speak(text: String) {
        speechJob?.cancel()
        _uiState.update { it.copy(speaking = true) }
        speechJob =
            viewModelScope.launch {
                // The reply is on screen already, so a voice that fails is not worth an error.
                val audio = gateway.speak(text)
                if (audio is Outcome.Ok) player.play(audio.value)
                _uiState.update { it.copy(speaking = false) }
            }
    }

    fun toggleMic() {
        val state = _uiState.value
        if (state.streaming || state.transcribing || state.photoBusy) return
        if (state.recording) {
            stopRecording()
        } else {
            stopSpeaking()
            startRecording(handsFree = false)
        }
    }

    private fun startRecording(handsFree: Boolean) {
        val id = ++recordingId
        val onOver: ((Boolean) -> Unit)? =
            if (handsFree) {
                { heard -> viewModelScope.launch { onSpeechOver(id, heard) } }
            } else {
                null
            }
        this.handsFree = handsFree
        if (!recorder.start(onOver)) {
            _uiState.update {
                it.copy(recording = false, micError = "Could not start recording.")
            }
            return
        }
        _uiState.update { it.copy(recording = true, micError = null) }
    }

    private fun stopRecording() {
        val send = handsFree
        handsFree = false
        _uiState.update { it.copy(recording = false, transcribing = true, micError = null) }
        viewModelScope.launch {
            var file: File? = null
            var spoken: String? = null
            try {
                // Assigned inside the block so a cancelled resume cannot drop the returned file.
                val stopped = withContext(Dispatchers.IO) { recorder.stop().also { file = it } }
                if (stopped == null || !stopped.isFile || stopped.length() <= WavEncoder.WAV_HEADER_BYTES) {
                    _uiState.update {
                        it.copy(
                            recording = false,
                            transcribing = false,
                            micError = "That recording could not be saved.",
                        )
                    }
                    return@launch
                }
                val bytes = withContext(Dispatchers.IO) { stopped.readBytes() }
                when (val outcome = gateway.transcribe(bytes)) {
                    is Outcome.Ok -> {
                        val transcript = outcome.value.text.trim()
                        if (transcript.isEmpty()) {
                            _uiState.update { it.copy(micError = NO_SPEECH_MESSAGE) }
                        } else if (send) {
                            spoken = transcript
                        } else {
                            _uiState.update { state ->
                                state.copy(
                                    composerText =
                                        appendTranscript(state.composerText, transcript),
                                    micError = null,
                                )
                            }
                        }
                    }
                    is Outcome.Err -> {
                        _uiState.update { it.copy(micError = outcome.error.displayMessage) }
                    }
                }
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                _uiState.update {
                    it.copy(
                        micError =
                            error.message?.takeIf { message -> message.isNotBlank() }
                                ?: "The speech service could not be reached.",
                    )
                }
            } finally {
                file?.let { temp ->
                    withContext(NonCancellable + Dispatchers.IO) {
                        runCatching { temp.delete() }
                    }
                }
                _uiState.update { it.copy(transcribing = false) }
            }
            spoken?.let(::sendSpoken)
        }
    }

    /** Sends [transcript] as its own turn, leaving what is in the composer for the person to finish. */
    private fun sendSpoken(transcript: String) {
        val draft = _uiState.value
        startTurn(PendingTurn(text = transcript, images = emptyList()), spoken = true)
        _uiState.update { it.copy(composerText = draft.composerText, pendingImages = draft.pendingImages) }
    }

    private fun appendTranscript(
        current: String,
        transcript: String,
    ): String {
        val existing = current.trim()
        val combined = if (existing.isEmpty()) transcript else "$existing $transcript"
        return combined.take(MAX_CHAT_COMPOSER_CHARS)
    }

    private fun startTurn(
        turn: PendingTurn,
        spoken: Boolean = false,
    ) {
        val state = _uiState.value
        if (state.streaming || state.loading) return
        stopSpeaking()
        speakReply = spoken && !hidden
        val images = turn.images.take(MAX_CHAT_PHOTOS)
        val utterance =
            turn.text.trim().ifEmpty {
                if (images.isEmpty()) return else DEFAULT_PICTURE_PROMPT
            }
        val threadId =
            state.threadId ?: newId().also { created ->
                _uiState.update { it.copy(threadId = created) }
            }
        val existingConversationId = state.conversationId
        val wireConversationId = existingConversationId ?: threadId
        val history = buildHistory(state.messages)
        val request =
            ChatRequest(
                text = utterance,
                conversationId = wireConversationId,
                history = history,
                images = images,
            )
        failedTurn = null
        _uiState.update {
            it.copy(
                streaming = true,
                composerText = "",
                pendingImages = emptyList(),
                progressUpdates = emptyList(),
                error = null,
                canRetry = false,
                silentNote = false,
                micError = null,
                photoError = null,
            )
        }
        sendJob =
            viewModelScope.launch {
                var userId: Long? = null
                var assistantId: Long? = null
                val accumulated = StringBuilder()
                var finished = false
                try {
                    store.ensureConversation(threadId, existingConversationId)
                    userId = store.addMessage(threadId, ChatRole.User, utterance, images)
                    assistantId = store.addMessage(threadId, ChatRole.Assistant, "")
                    val sentAt = clock()
                    val userMessage = ChatMessage(userId, ChatRole.User, utterance, images, sentAt = sentAt)
                    val assistantMessage = ChatMessage(assistantId, ChatRole.Assistant, "", sentAt = sentAt)
                    _uiState.update {
                        it.copy(messages = it.messages + userMessage + assistantMessage)
                    }
                    gateway
                        .streamTurn(request)
                        .collect { event ->
                            when (event) {
                                is ChatTurnEvent.Delta -> {
                                    if (event.phase == "progress") {
                                        val update = event.text.trim()
                                        if (update.isNotEmpty()) {
                                            _uiState.update {
                                                it.copy(progressUpdates = it.progressUpdates + update)
                                            }
                                        }
                                    } else {
                                        accumulated.append(event.text)
                                        val content = accumulated.toString()
                                        store.updateMessageContent(assistantId, content)
                                        _uiState.update { current ->
                                            current.copy(
                                                messages =
                                                    current.messages.map {
                                                        if (it.id == assistantId) {
                                                            it.copy(content = content)
                                                        } else {
                                                            it
                                                        }
                                                    },
                                            )
                                        }
                                    }
                                }
                                is ChatTurnEvent.Done -> {
                                    finished = true
                                    completeTurn(
                                        threadId = threadId,
                                        userId = userId,
                                        assistantId = assistantId,
                                        accumulated = accumulated.toString(),
                                        done = event.done,
                                        wireConversationId = wireConversationId,
                                    )
                                }
                                is ChatTurnEvent.Error -> {
                                    throw TurnFailure(event.message)
                                }
                            }
                        }
                    if (!finished) throw TurnFailure(STREAM_ENDED_MESSAGE)
                } catch (error: CancellationException) {
                    withContext(NonCancellable) {
                        rollbackTurn(userId, assistantId, turn)
                    }
                    throw error
                } catch (error: TurnFailure) {
                    failTurn(userId, assistantId, turn, error.message ?: ApiError.FALLBACK_MESSAGE)
                } catch (error: ChatStreamException) {
                    failTurn(userId, assistantId, turn, error.error.displayMessage)
                } catch (error: Exception) {
                    failTurn(
                        userId,
                        assistantId,
                        turn,
                        error.message?.takeIf { it.isNotBlank() } ?: ApiError.FALLBACK_MESSAGE,
                    )
                } finally {
                    sendJob = null
                }
            }
    }

    private suspend fun completeTurn(
        threadId: String,
        userId: Long?,
        assistantId: Long?,
        accumulated: String,
        done: ChatDone,
        wireConversationId: String,
    ) {
        val persistedConversationId =
            done.conversationId?.takeIf { it.isNotBlank() } ?: wireConversationId
        val finalContent = accumulated.trim()
        if (finalContent.isNotEmpty() && assistantId != null) {
            store.finishMessage(assistantId, finalContent, done.traceId)
            store.touchConversation(threadId, persistedConversationId)
            if (speakReply) speak(finalContent)
            _uiState.update { state ->
                state.copy(
                    messages =
                        state.messages.map {
                            if (it.id == assistantId) {
                                it.copy(content = finalContent, traceId = done.traceId)
                            } else {
                                it
                            }
                        },
                    streaming = false,
                    progressUpdates = emptyList(),
                    silentNote = done.silent,
                    conversationId = persistedConversationId,
                    error = null,
                    canRetry = false,
                )
            }
        } else {
            val ids = listOfNotNull(userId, assistantId)
            try {
                store.deleteMessages(ids)
            } catch (_: Exception) {
                // The failed-to-store silent turn is still discarded from the thread view.
            }
            store.touchConversation(threadId, persistedConversationId)
            _uiState.update { state ->
                state.copy(
                    messages = state.messages.filterNot { it.id in ids },
                    streaming = false,
                    progressUpdates = emptyList(),
                    silentNote = done.silent,
                    conversationId = persistedConversationId,
                    error = null,
                    canRetry = false,
                )
            }
        }
        failedTurn = null
    }

    private suspend fun failTurn(
        userId: Long?,
        assistantId: Long?,
        turn: PendingTurn,
        message: String,
    ) {
        val ids = listOfNotNull(userId, assistantId)
        try {
            store.deleteMessages(ids)
        } catch (_: Exception) {
            // Keep the error state even if the cache rollback fails.
        }
        failedTurn = turn
        _uiState.update { state ->
            state.copy(
                messages = state.messages.filterNot { it.id in ids },
                streaming = false,
                progressUpdates = emptyList(),
                error = message,
                canRetry = true,
                // Only a draft kept beside a spoken turn can be here; it wins over the spoken text.
                composerText = state.composerText.ifBlank { turn.text },
                pendingImages = state.pendingImages.ifEmpty { turn.images },
                silentNote = false,
            )
        }
    }

    private suspend fun rollbackTurn(
        userId: Long?,
        assistantId: Long?,
        turn: PendingTurn,
    ) {
        val ids = listOfNotNull(userId, assistantId)
        try {
            store.deleteMessages(ids)
        } catch (_: Exception) {
            // Cancellation rollback is best effort on the cache.
        }
        _uiState.update { state ->
            state.copy(
                messages = state.messages.filterNot { it.id in ids },
                streaming = false,
                progressUpdates = emptyList(),
                error = null,
                canRetry = false,
                // Only a draft kept beside a spoken turn can be here; it wins over the spoken text.
                composerText = state.composerText.ifBlank { turn.text },
                pendingImages = state.pendingImages.ifEmpty { turn.images },
                silentNote = false,
            )
        }
    }

    private fun buildHistory(messages: List<ChatMessage>): List<ChatHistoryMessage> =
        messages
            .mapNotNull { message ->
                val content = message.content.trim()
                if (content.isEmpty()) {
                    null
                } else {
                    val clipped =
                        when (message.role) {
                            ChatRole.User -> content.takeLast(MAX_HISTORY_CHARS)
                            ChatRole.Assistant -> content.take(MAX_HISTORY_CHARS)
                        }
                    ChatHistoryMessage(
                        role = if (message.role == ChatRole.User) "user" else "assistant",
                        content = clipped,
                    )
                }
            }.takeLast(MAX_HISTORY_MESSAGES)

    override fun onCleared() {
        recorder.cancel()
    }

    companion object {
        private const val STREAM_ENDED_MESSAGE = "The conversation stream ended early."
        private const val NO_SPEECH_MESSAGE = "No speech was heard."
        private const val MIC_PERMISSION_MESSAGE = "Microphone permission is needed to record."

        fun factory(
            container: AppContainer,
            context: Context,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T {
                    val appContext = context.applicationContext
                    ChatCacheCleanup.register(container, appContext)
                    val database = ChatDatabase.get(appContext)
                    val repository =
                        ChatRepository(
                            apiProvider = {
                                container.apiClientFor(
                                    container.appSettings.serverUrl.first(),
                                )
                            },
                        )
                    val loader: suspend (Uri) -> Result<DownscaledPhoto> = { uri ->
                        PhotoDownscaler.load(appContext, uri)
                    }
                    return ChatViewModel(
                        gateway = repository,
                        store = ChatStore(database.chatDao()),
                        recorder = AndroidVoiceRecorder(appContext.cacheDir),
                        player = AndroidReplyPlayer(appContext),
                        photoLoader = loader,
                    ) as T
                }
            }
    }
}
