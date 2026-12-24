package org.biflok.android.feature.chat

import android.content.Context
import android.net.Uri
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File
import java.nio.file.Files

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class ChatViewModelTest {
    private lateinit var database: ChatDatabase
    private lateinit var store: ChatStore
    private lateinit var gateway: FakeChatGateway
    private lateinit var recorder: FakeVoiceRecorder
    private lateinit var player: FakeReplyPlayer
    private val viewModelStores = mutableListOf<ViewModelStore>()
    private var now = 0L
    private var idCounter = 0

    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
        val context = ApplicationProvider.getApplicationContext<Context>()
        database =
            Room
                .inMemoryDatabaseBuilder(context, ChatDatabase::class.java)
                .allowMainThreadQueries()
                .build()
        store =
            ChatStore(database.chatDao()) {
                now += 1
                now
            }
        gateway = FakeChatGateway()
        recorder = FakeVoiceRecorder()
        player = FakeReplyPlayer()
    }

    @After
    fun tearDown() {
        viewModelStores.forEach { it.clear() }
        viewModelStores.clear()
        database.close()
        Dispatchers.resetMain()
    }

    private fun newViewModel(
        storeOverride: ChatStore? = null,
        photoLoader: suspend (Uri) -> Result<DownscaledPhoto> = {
            Result.failure(IllegalStateException("not used"))
        },
    ): ChatViewModel {
        val vmStore = ViewModelStore()
        viewModelStores += vmStore
        val factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    ChatViewModel(
                        gateway = gateway,
                        store = storeOverride ?: store,
                        recorder = recorder,
                        player = player,
                        photoLoader = photoLoader,
                        clock = {
                            now += 1
                            now
                        },
                        newId = { "thread-${++idCounter}" },
                    ) as T
            }
        return ViewModelProvider(vmStore, factory)[ChatViewModel::class.java]
    }

    private suspend fun waitUntil(
        viewModel: ChatViewModel,
        description: String = "state",
        condition: () -> Boolean,
    ) {
        val deadline = System.currentTimeMillis() + 5_000
        while (!condition()) {
            if (System.currentTimeMillis() > deadline) {
                error("Timed out waiting for $description: ${viewModel.uiState.value}")
            }
            delay(10)
        }
    }

    @Test
    fun recognisedVoiceTurnsJoinTheThreadInTheOrderTheyWereSaid() =
        runBlocking {
            now = 1_000
            store.ensureConversation("thread-restored", "conv-restored")
            store.addMessage("thread-restored", ChatRole.User, "Typed first")
            store.addMessage("thread-restored", ChatRole.Assistant, "First reply")
            now = 1_009
            store.addMessage("thread-restored", ChatRole.User, "Typed later")

            fun said(
                turn: Long,
                channel: String,
                role: String,
                content: String,
            ) = ServerChatMessage("$turn:$role", turn, "1970-01-01T00:00:01.005Z", channel, role, content)
            gateway.thread =
                ServerChatThread(
                    listOf(
                        said(4, "console", "user", "Typed first"),
                        said(6, "voice", "user", "Turn on the office lamp"),
                        said(6, "voice", "assistant", "The office lamp is on."),
                    ),
                )

            val viewModel = newViewModel()
            waitUntil(viewModel, "voice turns") { viewModel.uiState.value.messages.size == 5 }

            val messages = viewModel.uiState.value.messages
            assertEquals(
                listOf("Typed first", "First reply", "Turn on the office lamp", "The office lamp is on.", "Typed later"),
                messages.map { it.content },
            )
            assertEquals("voice", messages[2].channel)
            assertTrue(messages[2].id < 0)
            assertEquals("1970-01-01T00:00:01.001Z", gateway.historySince.single())

            // A second refresh adds nothing it already shows.
            viewModel.refreshVoiceTurns()
            waitUntil(viewModel, "second refresh") { gateway.historySince.size == 2 }
            assertEquals(5, viewModel.uiState.value.messages.size)
        }

    @Test
    fun restoresLastConversationAndMessagesOnOpen() =
        runBlocking {
            store.ensureConversation("thread-restored", "conv-restored")
            store.addMessage(
                "thread-restored",
                ChatRole.User,
                "What is two plus two?",
                images = listOf("data:image/jpeg;base64,AAAA"),
            )
            val assistantId = store.addMessage("thread-restored", ChatRole.Assistant, "Four.")
            store.finishMessage(assistantId, "Four.", 42L)
            store.touchConversation("thread-restored", "conv-restored")

            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            val state = viewModel.uiState.value
            assertEquals("thread-restored", state.threadId)
            assertEquals("conv-restored", state.conversationId)
            assertEquals(2, state.messages.size)
            assertEquals(ChatRole.User, state.messages[0].role)
            assertEquals("What is two plus two?", state.messages[0].content)
            assertEquals(listOf("data:image/jpeg;base64,AAAA"), state.messages[0].images)
            assertEquals(ChatRole.Assistant, state.messages[1].role)
            assertEquals("Four.", state.messages[1].content)
            assertEquals(42L, state.messages[1].traceId)
        }

    @Test
    fun streamsDeltasPersistsAssistantMessageAsItStreamsAndStoresConversationId() =
        runBlocking {
            store.ensureConversation("thread-existing", "conv-abc")
            store.addMessage("thread-existing", ChatRole.User, "Hello")
            store.addMessage("thread-existing", ChatRole.Assistant, "Hi!")
            val events = Channel<ChatTurnEvent>(Channel.UNLIMITED)
            gateway.enqueue(events.receiveAsFlow())
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            viewModel.onComposerChange("What is two plus two?")
            viewModel.send()
            waitUntil(viewModel, "stream start") { viewModel.uiState.value.streaming }

            events.send(ChatTurnEvent.Delta("Two"))
            waitUntil(viewModel, "first delta") {
                val messages = viewModel.uiState.value.messages
                val last = messages.lastOrNull()
                last?.content == "Two"
            }
            assertTrue(viewModel.uiState.value.streaming)
            val streamingComposer = viewModel.uiState.value.composerText
            assertTrue(streamingComposer.isEmpty())
            val midStream = checkNotNull(store.restoreLastConversation())
            assertEquals("Two", midStream.messages.last().content)

            events.send(ChatTurnEvent.Delta(" plus two is four."))
            events.send(
                ChatTurnEvent.Done(
                    ChatDone(
                        turnId = "turn-1",
                        conversationId = "conv-next",
                        traceId = 42L,
                        silent = false,
                    ),
                ),
            )
            events.close()
            waitUntil(viewModel, "done") { !viewModel.uiState.value.streaming }

            val state = viewModel.uiState.value
            assertEquals("conv-next", state.conversationId)
            assertNull(state.error)
            assertFalse(state.canRetry)
            assertEquals(4, state.messages.size)
            assertEquals(ChatRole.User, state.messages[2].role)
            assertEquals("What is two plus two?", state.messages[2].content)
            assertEquals(ChatRole.Assistant, state.messages[3].role)
            assertEquals("Two plus two is four.", state.messages[3].content)
            assertEquals(42L, state.messages[3].traceId)

            val request = gateway.requests.single()
            assertEquals("What is two plus two?", request.text)
            assertEquals("conv-abc", request.conversationId)
            assertEquals(
                listOf(
                    ChatHistoryMessage("user", "Hello"),
                    ChatHistoryMessage("assistant", "Hi!"),
                ),
                request.history,
            )
            assertTrue(request.images.isEmpty())

            val stored = checkNotNull(store.restoreLastConversation())
            assertEquals("thread-existing", stored.threadId)
            assertEquals("conv-next", stored.conversationId)
            assertEquals(4, stored.messages.size)
            assertEquals("Two plus two is four.", stored.messages.last().content)
            assertEquals(42L, stored.messages.last().traceId)
        }

    @Test
    fun firstTurnSendsThreadIdAsConversationIdAndPersistsReturnedId() =
        runBlocking {
            gateway.enqueue(
                flowOf(
                    ChatTurnEvent.Delta("Four."),
                    ChatTurnEvent.Done(
                        ChatDone(
                            conversationId = "conv-returned",
                            traceId = 9L,
                            silent = false,
                        ),
                    ),
                ),
            )
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            viewModel.onComposerChange("What is two plus two?")
            viewModel.send()
            waitUntil(viewModel, "done") { !viewModel.uiState.value.streaming }

            val request = gateway.requests.single()
            assertEquals("thread-1", request.conversationId)
            assertEquals("conv-returned", viewModel.uiState.value.conversationId)
            val stored = checkNotNull(store.restoreLastConversation())
            assertEquals("thread-1", stored.threadId)
            assertEquals("conv-returned", stored.conversationId)
            assertEquals(2, stored.messages.size)
        }

    @Test
    fun errorShowsRetryRestoresComposerAndRetrySendsWithoutFailedTurnInHistory() =
        runBlocking {
            gateway.enqueue(
                flowOf(
                    ChatTurnEvent.Delta("Partial"),
                    ChatTurnEvent.Error("Conversation model unavailable", 7L),
                ),
            )
            gateway.enqueue(
                flowOf(
                    ChatTurnEvent.Delta("Four."),
                    ChatTurnEvent.Done(
                        ChatDone(conversationId = "conv-retry", traceId = 9L, silent = false),
                    ),
                ),
            )
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            viewModel.onComposerChange("What is two plus two?")
            viewModel.send()
            waitUntil(viewModel, "error") { viewModel.uiState.value.error != null }

            val failed = viewModel.uiState.value
            assertEquals("Conversation model unavailable", failed.error)
            assertTrue(failed.canRetry)
            assertTrue(failed.messages.isEmpty())
            assertEquals("What is two plus two?", failed.composerText)
            assertFalse(failed.streaming)
            val storedAfterFailure = checkNotNull(store.restoreLastConversation())
            assertTrue(storedAfterFailure.messages.isEmpty())

            viewModel.retry()
            waitUntil(viewModel, "retry done") {
                !viewModel.uiState.value.streaming && viewModel.uiState.value.messages.size == 2
            }

            val state = viewModel.uiState.value
            assertNull(state.error)
            assertFalse(state.canRetry)
            assertEquals("conv-retry", state.conversationId)
            assertEquals("Four.", state.messages.last().content)
            assertEquals(2, gateway.requests.size)
            assertEquals("What is two plus two?", gateway.requests[1].text)
            assertTrue(gateway.requests[1].history.isEmpty())
            val stored = checkNotNull(store.restoreLastConversation())
            assertEquals(2, stored.messages.size)
            assertEquals("conv-retry", stored.conversationId)
        }

    @Test
    fun stopCancelsStreamDiscardsPartialTurnAndRestoresComposer() =
        runBlocking {
            val events = Channel<ChatTurnEvent>(Channel.UNLIMITED)
            gateway.enqueue(events.receiveAsFlow())
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            viewModel.onComposerChange("What is two plus two?")
            viewModel.send()
            waitUntil(viewModel, "stream start") { viewModel.uiState.value.streaming }
            events.send(ChatTurnEvent.Delta("Partial"))
            waitUntil(viewModel, "delta") {
                val messages = viewModel.uiState.value.messages
                val last = messages.lastOrNull()
                last?.content == "Partial"
            }

            viewModel.stop()
            waitUntil(viewModel, "stopped") { !viewModel.uiState.value.streaming }

            val state = viewModel.uiState.value
            assertTrue(state.messages.isEmpty())
            assertEquals("What is two plus two?", state.composerText)
            assertNull(state.error)
            assertFalse(state.canRetry)
            val stored = checkNotNull(store.restoreLastConversation())
            assertTrue(stored.messages.isEmpty())
            events.close()
            Unit
        }

    @Test
    fun newChatClearsThreadAndStartsFreshConversationId() =
        runBlocking {
            store.ensureConversation("thread-old", "conv-old")
            store.addMessage("thread-old", ChatRole.User, "Hello")
            store.addMessage("thread-old", ChatRole.Assistant, "Hi!")
            gateway.enqueue(
                flowOf(
                    ChatTurnEvent.Delta("Four."),
                    ChatTurnEvent.Done(
                        ChatDone(conversationId = "conv-new", traceId = 5L, silent = false),
                    ),
                ),
            )
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }
            assertEquals("conv-old", viewModel.uiState.value.conversationId)

            viewModel.newChat()
            waitUntil(viewModel, "new chat") {
                val current = viewModel.uiState.value
                val messages = current.messages
                !current.loading && messages.isEmpty()
            }
            val reset = viewModel.uiState.value
            assertNotEquals("thread-old", reset.threadId)
            assertNull(reset.conversationId)
            assertNull(store.restoreLastConversation())

            viewModel.onComposerChange("What is two plus two?")
            viewModel.send()
            waitUntil(viewModel, "send") {
                val current = viewModel.uiState.value
                val messages = current.messages
                !current.streaming && messages.isNotEmpty()
            }
            val sent = gateway.requests.single()
            assertEquals(reset.threadId, sent.conversationId)
            val sentHistory = sent.history
            assertTrue(sentHistory.isEmpty())
            assertEquals("conv-new", viewModel.uiState.value.conversationId)
        }

    @Test
    fun recordedSpeechIsTranscribedIntoComposerAndTempFileDeleted() =
        runBlocking {
            val wav = WavEncoder.encode(byteArrayOf(1, 2, 3, 4, 5, 6))
            val tempFile = Files.createTempFile("biflok-voice-test", ".wav").toFile()
            tempFile.writeBytes(wav)
            recorder.stopFile = tempFile
            gateway.speechOutcomes +=
                Outcome.Ok(
                    SpeechTranscript(
                        text = "What is two plus two?",
                        ms = 120.0,
                        model = "whisper",
                    ),
                )
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            viewModel.toggleMic()
            assertTrue(viewModel.uiState.value.recording)
            assertEquals(1, recorder.started)

            viewModel.toggleMic()
            waitUntil(viewModel, "transcript") { !viewModel.uiState.value.transcribing }

            val state = viewModel.uiState.value
            assertFalse(state.recording)
            assertNull(state.micError)
            assertEquals("What is two plus two?", state.composerText)
            assertEquals(1, recorder.stopped)
            assertTrue(recorder.stopThread != Thread.currentThread())
            assertTrue(gateway.transcribedWav.contentEquals(wav))
            assertFalse(tempFile.exists())

            viewModel.onComposerChange("Please answer:")
            recorder.stopFile = writeTempWav()
            gateway.speechOutcomes +=
                Outcome.Ok(SpeechTranscript(text = "What is two plus two?", ms = 1.0, model = "m"))
            viewModel.toggleMic()
            viewModel.toggleMic()
            waitUntil(viewModel, "appended transcript") {
                val current = viewModel.uiState.value
                val composerText = current.composerText
                !current.transcribing && composerText.endsWith("two plus two?")
            }
            assertEquals(
                "Please answer: What is two plus two?",
                viewModel.uiState.value.composerText,
            )
        }

    @Test
    fun speechErrorsAndPermissionProblemsAreShownGracefully() =
        runBlocking {
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            viewModel.onMicPermissionDenied()
            assertEquals(
                "Microphone permission is needed to record.",
                viewModel.uiState.value.micError,
            )

            recorder.startResult = false
            viewModel.toggleMic()
            assertEquals("Could not start recording.", viewModel.uiState.value.micError)
            assertFalse(viewModel.uiState.value.recording)

            recorder.startResult = true
            val tempFile = writeTempWav()
            recorder.stopFile = tempFile
            gateway.speechOutcomes +=
                Outcome.Err(ApiError.Conflict("Speech is turned off in Settings.", null))
            viewModel.toggleMic()
            viewModel.toggleMic()
            waitUntil(viewModel, "speech error") {
                !viewModel.uiState.value.transcribing && viewModel.uiState.value.micError != null
            }
            assertEquals(
                "Speech is turned off in Settings.",
                viewModel.uiState.value.micError,
            )
            assertFalse(tempFile.exists())
            val composerAfterSpeechError = viewModel.uiState.value.composerText
            assertTrue(composerAfterSpeechError.isEmpty())
        }

    @Test
    fun photoAttachmentAddsDataUrlUpToLimitAndCanBeRemoved() =
        runBlocking {
            val loadedUris = mutableListOf<Uri>()
            val photo =
                DownscaledPhoto(
                    dataUrl = "data:image/jpeg;base64,PHOTO",
                    width = 1600,
                    height = 1200,
                    byteSize = 123,
                )
            val viewModel =
                newViewModel(
                    photoLoader = { uri ->
                        loadedUris += uri
                        Result.success(photo)
                    },
                )
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            val uri = Uri.parse("content://test/photo")
            viewModel.onPhotoSelected(uri)
            waitUntil(viewModel, "photo") { viewModel.uiState.value.pendingImages.size == 1 }
            assertEquals(listOf(uri), loadedUris)
            assertEquals(listOf(photo.dataUrl), viewModel.uiState.value.pendingImages)
            assertFalse(viewModel.uiState.value.photoBusy)

            viewModel.removePhoto(0)
            val imagesAfterRemove = viewModel.uiState.value.pendingImages
            assertTrue(imagesAfterRemove.isEmpty())
            loadedUris.clear()

            repeat(MAX_CHAT_PHOTOS) {
                viewModel.onPhotoSelected(uri)
                waitUntil(viewModel, "photo $it") {
                    viewModel.uiState.value.pendingImages.size == it + 1
                }
            }
            viewModel.onPhotoSelected(uri)
            assertEquals(
                "Up to $MAX_CHAT_PHOTOS pictures a message.",
                viewModel.uiState.value.photoError,
            )
            assertEquals(MAX_CHAT_PHOTOS, viewModel.uiState.value.pendingImages.size)
            assertEquals(MAX_CHAT_PHOTOS, loadedUris.size)
        }

    @Test
    fun photoFailureIsShownAndPictureOnlyTurnUsesDefaultPrompt() =
        runBlocking {
            var fail = true
            val photo = DownscaledPhoto("data:image/jpeg;base64,PHOTO", 100, 100, 10)
            val viewModel =
                newViewModel(
                    photoLoader = {
                        if (fail) {
                            Result.failure(IllegalArgumentException("That picture could not be read."))
                        } else {
                            Result.success(photo)
                        }
                    },
                )
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            viewModel.onPhotoSelected(Uri.parse("content://test/photo"))
            waitUntil(viewModel, "photo failure") {
                viewModel.uiState.value.photoError != null
            }
            assertEquals("That picture could not be read.", viewModel.uiState.value.photoError)
            val imagesAfterFailure = viewModel.uiState.value.pendingImages
            assertTrue(imagesAfterFailure.isEmpty())

            fail = false
            viewModel.onPhotoSelected(Uri.parse("content://test/photo"))
            waitUntil(viewModel, "photo") { viewModel.uiState.value.pendingImages.size == 1 }
            gateway.enqueue(
                flowOf(
                    ChatTurnEvent.Delta("A picture."),
                    ChatTurnEvent.Done(ChatDone(conversationId = "conv-pic", traceId = 2L)),
                ),
            )
            viewModel.send()
            waitUntil(viewModel, "picture turn done") {
                !viewModel.uiState.value.streaming && viewModel.uiState.value.messages.size == 2
            }
            val request = gateway.requests.single()
            assertEquals("What is in this picture?", request.text)
            assertEquals(listOf(photo.dataUrl), request.images)
            val sentMessages = viewModel.uiState.value.messages
            val firstMessage = sentMessages.first()
            assertEquals(listOf(photo.dataUrl), firstMessage.images)
        }

    @Test
    fun silentDoneDiscardsTurnShowsSilentNoteAndPersistsConversationId() =
        runBlocking {
            gateway.enqueue(
                flowOf(
                    ChatTurnEvent.Done(
                        ChatDone(
                            conversationId = "conv-silent",
                            traceId = null,
                            silent = true,
                        ),
                    ),
                ),
            )
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            viewModel.onComposerChange("What is two plus two?")
            viewModel.send()
            waitUntil(viewModel, "silent done") { !viewModel.uiState.value.streaming }

            val state = viewModel.uiState.value
            assertTrue(state.silentNote)
            assertTrue(state.messages.isEmpty())
            assertNull(state.error)
            assertFalse(state.canRetry)
            assertEquals("conv-silent", state.conversationId)
            val stored = checkNotNull(store.restoreLastConversation())
            assertEquals("conv-silent", stored.conversationId)
            assertTrue(stored.messages.isEmpty())
        }

    @Test
    fun sendIsBlockedWhileRecordingTranscribingOrProcessingPhoto() =
        runBlocking {
            val photoGate = CompletableDeferred<Unit>()
            val photo = DownscaledPhoto("data:image/jpeg;base64,PHOTO", 100, 100, 10)
            val viewModel =
                newViewModel(
                    photoLoader = {
                        photoGate.await()
                        Result.success(photo)
                    },
                )
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }
            viewModel.onComposerChange("What is two plus two?")

            viewModel.toggleMic()
            assertTrue(viewModel.uiState.value.recording)
            viewModel.send()
            assertFalse(viewModel.uiState.value.streaming)
            assertTrue(gateway.requests.isEmpty())

            val speechGate = CompletableDeferred<Unit>()
            gateway.transcribeGate = speechGate
            recorder.stopFile = writeTempWav()
            viewModel.toggleMic()
            waitUntil(viewModel, "transcribing") { viewModel.uiState.value.transcribing }
            viewModel.send()
            assertFalse(viewModel.uiState.value.streaming)
            assertTrue(gateway.requests.isEmpty())
            speechGate.complete(Unit)
            waitUntil(viewModel, "transcribe done") { !viewModel.uiState.value.transcribing }

            viewModel.onPhotoSelected(Uri.parse("content://test/photo"))
            waitUntil(viewModel, "photo busy") { viewModel.uiState.value.photoBusy }
            viewModel.send()
            assertFalse(viewModel.uiState.value.streaming)
            assertTrue(gateway.requests.isEmpty())
            photoGate.complete(Unit)
            waitUntil(viewModel, "photo done") {
                !viewModel.uiState.value.photoBusy && viewModel.uiState.value.pendingImages.size == 1
            }
        }

    @Test
    fun retryIsBlockedWhileRecordingTranscribingOrProcessingPhoto() =
        runBlocking {
            val photoGate = CompletableDeferred<Unit>()
            val photo = DownscaledPhoto("data:image/jpeg;base64,PHOTO", 100, 100, 10)
            val viewModel =
                newViewModel(
                    photoLoader = {
                        photoGate.await()
                        Result.success(photo)
                    },
                )
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }
            gateway.enqueue(flowOf(ChatTurnEvent.Error("Conversation model unavailable", 7L)))
            viewModel.onComposerChange("What is two plus two?")
            viewModel.send()
            waitUntil(viewModel, "error") { viewModel.uiState.value.error != null }
            assertTrue(viewModel.uiState.value.canRetry)
            assertEquals(1, gateway.requests.size)

            viewModel.toggleMic()
            assertTrue(viewModel.uiState.value.recording)
            viewModel.retry()
            assertFalse(viewModel.uiState.value.streaming)
            assertEquals(1, gateway.requests.size)

            val speechGate = CompletableDeferred<Unit>()
            gateway.transcribeGate = speechGate
            recorder.stopFile = writeTempWav()
            viewModel.toggleMic()
            waitUntil(viewModel, "transcribing") { viewModel.uiState.value.transcribing }
            viewModel.retry()
            assertFalse(viewModel.uiState.value.streaming)
            assertEquals(1, gateway.requests.size)
            speechGate.complete(Unit)
            waitUntil(viewModel, "transcribe done") { !viewModel.uiState.value.transcribing }

            viewModel.onPhotoSelected(Uri.parse("content://test/photo"))
            waitUntil(viewModel, "photo busy") { viewModel.uiState.value.photoBusy }
            viewModel.retry()
            assertFalse(viewModel.uiState.value.streaming)
            assertTrue(viewModel.uiState.value.canRetry)
            assertEquals(1, gateway.requests.size)
            photoGate.complete(Unit)
            waitUntil(viewModel, "photo done") { !viewModel.uiState.value.photoBusy }

            gateway.enqueue(
                flowOf(
                    ChatTurnEvent.Delta("Four."),
                    ChatTurnEvent.Done(ChatDone(conversationId = "conv-retry", traceId = 9L)),
                ),
            )
            viewModel.retry()
            waitUntil(viewModel, "retry done") {
                !viewModel.uiState.value.streaming && viewModel.uiState.value.messages.size == 2
            }
            assertEquals(2, gateway.requests.size)
            val finalState = viewModel.uiState.value
            val finalMessage = finalState.messages.last()
            assertEquals("Four.", finalMessage.content)
        }

    @Test
    fun transcriptIsClampedToComposerLimit() =
        runBlocking {
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }
            val existing = "a".repeat(MAX_CHAT_COMPOSER_CHARS - 2)
            viewModel.onComposerChange(existing)
            recorder.stopFile = writeTempWav()
            gateway.speechOutcomes +=
                Outcome.Ok(SpeechTranscript(text = "tail", ms = 1.0, model = "m"))

            viewModel.toggleMic()
            viewModel.toggleMic()
            waitUntil(viewModel, "transcript clamped") {
                !viewModel.uiState.value.transcribing &&
                    viewModel.uiState.value.composerText.length == MAX_CHAT_COMPOSER_CHARS
            }

            val composerText = viewModel.uiState.value.composerText
            assertEquals(MAX_CHAT_COMPOSER_CHARS, composerText.length)
            assertTrue(composerText.startsWith(existing))
            assertTrue(composerText.endsWith(" t"))
        }

    @Test
    fun sessionCacheClearHookWithoutViewModelEmptiesDatabaseAndNextViewModelSeesNoHistory() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        ChatDatabase.resetForTests()
        context.deleteDatabase(ChatDatabase.DATABASE_NAME)
        try {
            val shared = ChatDatabase.get(context)
            runBlocking {
                val seed = ChatStore(shared.chatDao())
                seed.ensureConversation("thread-old", "conv-old")
                seed.addMessage("thread-old", ChatRole.User, "Old secret")
                seed.addMessage("thread-old", ChatRole.Assistant, "Old reply")
            }
            val hooks = mutableListOf<() -> Unit>()
            ChatCacheCleanup.registerHooks({ hook -> hooks += hook }, context)
            ChatCacheCleanup.registerHooks({ hook -> hooks += hook }, context)
            assertEquals(1, hooks.size)

            hooks.single().invoke()

            runBlocking {
                assertNull(shared.chatDao().lastConversation())
                assertTrue(shared.chatDao().messages("thread-old").isEmpty())
                val viewModel = newViewModel(storeOverride = ChatStore(shared.chatDao()))
                waitUntil(viewModel, "fresh restore") { !viewModel.uiState.value.loading }
                val state = viewModel.uiState.value
                assertTrue(state.messages.isEmpty())
                assertNull(state.conversationId)
                assertNotEquals("thread-old", state.threadId)
            }
        } finally {
            ChatDatabase.resetForTests()
            context.deleteDatabase(ChatDatabase.DATABASE_NAME)
        }
    }

    @Test
    fun suspendCacheClearEmptiesSharedDatabase() =
        runBlocking {
            val context = ApplicationProvider.getApplicationContext<Context>()
            ChatDatabase.resetForTests()
            context.deleteDatabase(ChatDatabase.DATABASE_NAME)
            try {
                val shared = ChatDatabase.get(context)
                val seed = ChatStore(shared.chatDao())
                seed.ensureConversation("thread-old", "conv-old")
                seed.addMessage("thread-old", ChatRole.User, "Old secret")

                ChatCacheCleanup.clear(context)

                assertNull(shared.chatDao().lastConversation())
                assertTrue(shared.chatDao().messages("thread-old").isEmpty())
            } finally {
                ChatDatabase.resetForTests()
                context.deleteDatabase(ChatDatabase.DATABASE_NAME)
            }
        }

    private fun enqueueReply(text: String) =
        gateway.enqueue(flowOf(ChatTurnEvent.Delta(text), ChatTurnEvent.Done(ChatDone(conversationId = "conv", silent = false))))

    @Test
    fun assistantListensSendsWhatWasSaidAndReadsTheReplyAloud() =
        runBlocking {
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }
            viewModel.onComposerChange("Half a draft")
            recorder.stopFile = writeTempWav()
            gateway.speechOutcomes += Outcome.Ok(SpeechTranscript(text = "Is the door locked?"))
            enqueueReply("Yes, it is.")

            viewModel.listen()
            assertTrue(viewModel.uiState.value.recording)
            checkNotNull(recorder.onOver)(true)
            waitUntil(viewModel, "spoken reply") { player.played.isNotEmpty() }

            assertEquals("Is the door locked?", gateway.requests.single().text)
            assertEquals(listOf("Yes, it is."), player.played)
            assertEquals("Half a draft", viewModel.uiState.value.composerText)
            assertTrue(viewModel.uiState.value.speaking)
            player.end.complete(Unit)
            waitUntil(viewModel, "speech end") { !viewModel.uiState.value.speaking }
        }

    @Test
    fun assistantSendsNothingWhenNothingWasSaid() =
        runBlocking {
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }

            viewModel.listen()
            checkNotNull(recorder.onOver)(false)
            waitUntil(viewModel, "end of listening") { !viewModel.uiState.value.recording }

            assertEquals("No speech was heard.", viewModel.uiState.value.micError)
            assertEquals(1, recorder.cancelled)
            assertTrue(gateway.transcribedWavs.isEmpty())
            assertTrue(gateway.requests.isEmpty())
        }

    @Test
    fun leavingTheChatStopsListeningAndSpeaking() =
        runBlocking {
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }
            viewModel.listen()
            viewModel.onHidden()
            assertFalse(viewModel.uiState.value.recording)
            assertEquals(1, recorder.cancelled)

            recorder.stopFile = writeTempWav()
            gateway.speechOutcomes += Outcome.Ok(SpeechTranscript(text = "Hello"))
            enqueueReply("Hi!")
            viewModel.listen()
            checkNotNull(recorder.onOver)(true)
            waitUntil(viewModel, "spoken reply") { player.played.isNotEmpty() }
            viewModel.onHidden()
            waitUntil(viewModel, "silence") { player.stopped == 1 }
            assertFalse(viewModel.uiState.value.speaking)
        }

    @Test
    fun leavingWhileTranscribingStillSendsButAnswersSilently() =
        runBlocking {
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }
            val gate = CompletableDeferred<Unit>()
            gateway.transcribeGate = gate
            gateway.speechOutcomes += Outcome.Ok(SpeechTranscript(text = "Hello"))
            enqueueReply("Hi!")
            recorder.stopFile = writeTempWav()
            viewModel.listen()
            checkNotNull(recorder.onOver)(true)
            waitUntil(viewModel, "transcribing") { viewModel.uiState.value.transcribing }
            viewModel.onHidden()
            gate.complete(Unit)
            waitUntil(viewModel, "reply") { viewModel.uiState.value.messages.size == 2 && !viewModel.uiState.value.streaming }
            assertTrue(gateway.spoken.isEmpty())
        }

    @Test
    fun failedSpokenTurnKeepsTheDraftAndCanBeRetried() =
        runBlocking {
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }
            viewModel.onComposerChange("Half a draft")
            gateway.speechOutcomes += Outcome.Ok(SpeechTranscript(text = "Hello"))
            val events = Channel<ChatTurnEvent>(Channel.UNLIMITED)
            gateway.enqueue(events.receiveAsFlow())
            recorder.stopFile = writeTempWav()
            viewModel.listen()
            checkNotNull(recorder.onOver)(true)
            waitUntil(viewModel, "stream") { gateway.requests.size == 1 }
            events.send(ChatTurnEvent.Error("Unavailable", null))
            waitUntil(viewModel, "error") { viewModel.uiState.value.canRetry }
            assertEquals("Half a draft", viewModel.uiState.value.composerText)
        }

    @Test
    fun typedTurnsAreNotReadAloud() =
        runBlocking {
            enqueueReply("Four.")
            val viewModel = newViewModel()
            waitUntil(viewModel, "restore") { !viewModel.uiState.value.loading }
            viewModel.onComposerChange("What is two plus two?")
            viewModel.send()
            waitUntil(viewModel, "done") { viewModel.uiState.value.messages.size == 2 && !viewModel.uiState.value.streaming }
            assertTrue(gateway.spoken.isEmpty())
        }

    private fun writeTempWav(): File {
        val file = Files.createTempFile("biflok-voice-test", ".wav").toFile()
        file.writeBytes(WavEncoder.encode(byteArrayOf(1, 2, 3, 4, 5, 6)))
        return file
    }
}

private class FakeChatGateway : ChatGateway {
    val requests = mutableListOf<ChatRequest>()
    val transcribedWavs = mutableListOf<ByteArray>()
    val speechOutcomes = ArrayDeque<Outcome<SpeechTranscript>>()
    var transcribeGate: CompletableDeferred<Unit>? = null
    private val flows = ArrayDeque<Flow<ChatTurnEvent>>()

    var thread = ServerChatThread()
    val historySince = mutableListOf<String?>()

    val transcribedWav: ByteArray
        get() = transcribedWavs.last()

    override suspend fun history(since: String?): Outcome<ServerChatThread> {
        historySince += since
        return Outcome.Ok(thread)
    }

    fun enqueue(flow: Flow<ChatTurnEvent>) {
        flows += flow
    }

    override fun streamTurn(request: ChatRequest): Flow<ChatTurnEvent> {
        requests += request
        return flows.removeFirstOrNull() ?: flowOf()
    }

    val spoken = mutableListOf<String>()

    override suspend fun speak(text: String): Outcome<ByteArray> {
        spoken += text
        return Outcome.Ok(text.toByteArray())
    }

    override suspend fun transcribe(wav: ByteArray): Outcome<SpeechTranscript> {
        transcribeGate?.await()
        transcribedWavs += wav
        return speechOutcomes.removeFirstOrNull()
            ?: Outcome.Err(ApiError.Server("unexpected transcribe call"))
    }
}

private class FakeReplyPlayer : ReplyPlayer {
    val played = mutableListOf<String>()
    var stopped = 0

    /** Completed by a test when the clip should end. */
    val end = CompletableDeferred<Unit>()

    override suspend fun play(audio: ByteArray) {
        played += audio.decodeToString()
        try {
            end.await()
        } catch (error: CancellationException) {
            stopped += 1
            throw error
        }
    }
}

private class FakeVoiceRecorder : VoiceRecorder {
    var startResult = true
    var stopFile: File? = null
    var started = 0
    var stopped = 0
    var cancelled = 0
    var stopThread: Thread? = null

    var onOver: ((Boolean) -> Unit)? = null

    override fun start(onOver: ((heardSpeech: Boolean) -> Unit)?): Boolean {
        started += 1
        this.onOver = onOver
        return startResult
    }

    override suspend fun stop(): File? {
        stopped += 1
        stopThread = Thread.currentThread()
        return stopFile
    }

    override fun cancel() {
        cancelled += 1
    }
}
