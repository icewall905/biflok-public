package org.biflok.android.feature.chat

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import org.biflok.android.BiflokApp
import org.biflok.android.core.ui.BiflokMark
import org.biflok.android.core.ui.MarkdownText
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors
import org.biflok.android.feature.assist.AssistRequests

@Composable
fun ChatScreen(modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val app = context.applicationContext as BiflokApp
    val factory = remember(app) { ChatViewModel.factory(app.container, context) }
    val chatViewModel: ChatViewModel = viewModel(factory = factory)
    ChatScreen(viewModel = chatViewModel, modifier = modifier, assistRequests = app.container.assistRequests)
}

@Composable
fun ChatScreen(
    viewModel: ChatViewModel,
    modifier: Modifier = Modifier,
    assistRequests: AssistRequests? = null,
) {
    val state by viewModel.uiState.collectAsState()
    val context = LocalContext.current
    // Coming back to the chat shows what Home Assistant heard from you in the meantime.
    LifecycleResumeEffect(viewModel) {
        viewModel.refreshVoiceTurns()
        onPauseOrDispose { viewModel.onHidden() }
    }
    val photoPicker =
        rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
            if (uri != null) viewModel.onPhotoSelected(uri)
        }
    val micPermission =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (granted) {
                viewModel.toggleMic()
            } else {
                viewModel.onMicPermissionDenied()
            }
        }
    val assistMicPermission =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (granted) viewModel.listen() else viewModel.onMicPermissionDenied()
        }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(assistRequests, viewModel, lifecycle) {
        val requests = assistRequests ?: return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            requests.pending.filterNotNull().collect {
                viewModel.uiState.first { !it.loading }
                // Coming back may lock the app, which takes this screen away on the next frame;
                // the request then waits for the unlock instead of listening behind it.
                repeat(2) { withFrameNanos {} }
                if (requests.take()) {
                    if (hasMicPermission(context)) {
                        viewModel.listen()
                    } else {
                        assistMicPermission.launch(Manifest.permission.RECORD_AUDIO)
                    }
                }
            }
        }
    }
    ChatContent(
        state = state,
        onComposerChange = viewModel::onComposerChange,
        onSend = viewModel::send,
        onStop = viewModel::stop,
        onRetry = viewModel::retry,
        onNewChat = viewModel::newChat,
        onPickPhoto = {
            photoPicker.launch(
                PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly),
            )
        },
        onRemovePhoto = viewModel::removePhoto,
        onMic = {
            if (hasMicPermission(context)) {
                viewModel.toggleMic()
            } else {
                micPermission.launch(Manifest.permission.RECORD_AUDIO)
            }
        },
        modifier = modifier,
        onStopSpeaking = viewModel::stopSpeaking,
    )
}

private fun hasMicPermission(context: Context): Boolean =
    ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

@Composable
fun ChatContent(
    state: ChatUiState,
    onComposerChange: (String) -> Unit,
    onSend: () -> Unit,
    onStop: () -> Unit,
    onRetry: () -> Unit,
    onNewChat: () -> Unit,
    onPickPhoto: () -> Unit,
    onRemovePhoto: (Int) -> Unit,
    onMic: () -> Unit,
    modifier: Modifier = Modifier,
    onStopSpeaking: () -> Unit = {},
) {
    val listState = rememberLazyListState()
    val lastMessage = state.messages.lastOrNull()
    val lastContentLength = if (lastMessage != null) lastMessage.content.length else 0
    LaunchedEffect(state.messages.size, state.streaming, lastContentLength) {
        if (state.messages.isNotEmpty()) {
            listState.scrollToItem(state.messages.lastIndex)
        }
    }
    Column(
        modifier = modifier.fillMaxSize().imePadding().testTag("chat_screen"),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "Chat",
                style = MaterialTheme.typography.titleLarge,
                modifier = Modifier.weight(1f),
            )
            if (state.speaking) {
                TextButton(onClick = onStopSpeaking, modifier = Modifier.testTag("chat_stop_speaking")) {
                    Text("Stop speaking")
                }
            }
            TextButton(
                onClick = onNewChat,
                enabled = !state.streaming && !state.loading,
                modifier = Modifier.testTag("chat_new"),
            ) {
                Text("New chat")
            }
        }
        if (state.loading) {
            Box(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                contentAlignment = Alignment.Center,
            ) {
                CircularProgressIndicator()
            }
        } else {
            LazyColumn(
                state = listState,
                modifier = Modifier.weight(1f).fillMaxWidth().testTag("chat_messages"),
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                if (state.messages.isEmpty() &&
                    !state.streaming &&
                    state.error == null &&
                    !state.silentNote
                ) {
                    item {
                        ChatEmptyState(
                            onPrompt = { prompt ->
                                onComposerChange(prompt)
                                onSend()
                            },
                        )
                    }
                }
                itemsIndexed(state.messages, key = { _, message -> message.id }) { index, message ->
                    val streamingHere =
                        state.streaming &&
                            index == state.messages.lastIndex &&
                            message.role == ChatRole.Assistant
                    ChatBubble(
                        message = message,
                        streamingHere = streamingHere,
                        progressUpdates = if (streamingHere) state.progressUpdates else emptyList(),
                    )
                }
                if (state.error != null) {
                    item {
                        Surface(
                            shape = RoundedCornerShape(12.dp),
                            color = MaterialTheme.colorScheme.errorContainer,
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(
                                modifier = Modifier.padding(12.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Text(
                                    text = state.error,
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onErrorContainer,
                                    modifier = Modifier.testTag("chat_error"),
                                )
                                if (state.canRetry) {
                                    Button(
                                        onClick = onRetry,
                                        enabled =
                                            !state.streaming &&
                                                !state.loading &&
                                                !state.recording &&
                                                !state.transcribing &&
                                                !state.photoBusy,
                                        modifier = Modifier.testTag("chat_retry"),
                                    ) {
                                        Text("Retry")
                                    }
                                }
                            }
                        }
                    }
                }
                if (state.silentNote) {
                    item {
                        Text(
                            text = "It stayed silent for that turn.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.testTag("chat_silent"),
                        )
                    }
                }
            }
        }
        ChatComposer(
            state = state,
            onComposerChange = onComposerChange,
            onSend = onSend,
            onStop = onStop,
            onPickPhoto = onPickPhoto,
            onRemovePhoto = onRemovePhoto,
            onMic = onMic,
        )
    }
}

/** Where a turn read back from the server was said, for the line above its bubble. */
internal fun channelLabel(channel: String): String =
    when (channel) {
        "voice" -> "Said aloud"
        "matrix" -> "Matrix"
        else -> "Elsewhere"
    }

@Composable
private fun ChatBubble(
    message: ChatMessage,
    streamingHere: Boolean,
    progressUpdates: List<String>,
) {
    val isUser = message.role == ChatRole.User
    val c = LocalBiflokColors.current
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = if (isUser) Arrangement.End else Arrangement.Start,
        verticalAlignment = Alignment.Bottom,
    ) {
        if (!isUser) {
            BiflokMark(size = 28.dp, animated = streamingHere, modifier = Modifier.padding(end = 8.dp, bottom = 2.dp))
        }
        Surface(
            shape =
                if (isUser) {
                    RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp, bottomStart = 20.dp, bottomEnd = 6.dp)
                } else {
                    RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp, bottomStart = 6.dp, bottomEnd = 20.dp)
                },
            color =
                if (isUser) {
                    MaterialTheme.colorScheme.primary
                } else {
                    MaterialTheme.colorScheme.surface
                },
            contentColor =
                if (isUser) {
                    MaterialTheme.colorScheme.onPrimary
                } else {
                    MaterialTheme.colorScheme.onSurface
                },
            border = if (isUser) null else BorderStroke(1.dp, c.line),
            modifier =
                Modifier
                    .widthIn(max = 520.dp)
                    .padding(start = if (isUser) 48.dp else 0.dp, end = if (isUser) 0.dp else 24.dp)
                    .testTag(if (isUser) "chat_bubble_user" else "chat_bubble_assistant"),
        ) {
            Column(
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (isUser && message.channel != null) {
                    Text(
                        text = channelLabel(message.channel),
                        style = MaterialTheme.typography.labelSmall,
                        modifier = Modifier.testTag("chat_bubble_channel"),
                    )
                }
                if (message.images.isNotEmpty()) {
                    Row(
                        modifier = Modifier.horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        message.images.forEachIndexed { index, dataUrl ->
                            PhotoThumbnail(
                                dataUrl = dataUrl,
                                contentDescription = "Picture ${index + 1} sent with this message",
                                modifier =
                                    Modifier
                                        .size(120.dp)
                                        .clip(RoundedCornerShape(10.dp)),
                            )
                        }
                    }
                }
                if (!isUser) {
                    if (progressUpdates.isNotEmpty()) {
                        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            progressUpdates.forEach { update ->
                                Text(
                                    text = "• $update",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                    if (message.content.isNotEmpty()) {
                        MarkdownText(
                            markdown = message.content,
                            modifier = Modifier.testTag("chat_markdown"),
                        )
                    } else if (streamingHere) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                            Text(
                                text = "Thinking…",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                } else if (message.content.isNotEmpty()) {
                    Text(
                        text = message.content,
                        style = MaterialTheme.typography.bodyLarge,
                    )
                }
            }
        }
    }
}

/** Things a person might ask first; tapping one sends it. */
private val ChatStarters =
    listOf(
        "What's on today?",
        "Turn off the lights in the office",
        "Remind me to call mum at 6",
        "What's the weather tomorrow?",
    )

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ChatEmptyState(onPrompt: (String) -> Unit) {
    val c = LocalBiflokColors.current
    Column(
        modifier = Modifier.fillMaxWidth().padding(top = 40.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        BiflokMark(size = 64.dp)
        Text("Ask Biflok anything", style = MaterialTheme.typography.titleLarge)
        Text(
            text = "Say something the way you would to a speaker.",
            style = MaterialTheme.typography.bodyMedium,
            color = c.muted,
            textAlign = TextAlign.Center,
            modifier = Modifier.testTag("chat_empty"),
        )
        FlowRow(
            modifier = Modifier.padding(top = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.CenterHorizontally),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            ChatStarters.forEach { prompt ->
                Surface(
                    onClick = { onPrompt(prompt) },
                    shape = RoundedCornerShape(50),
                    color = MaterialTheme.colorScheme.surface,
                    border = BorderStroke(1.dp, c.line),
                ) {
                    Text(
                        text = prompt,
                        style = MaterialTheme.typography.labelLarge,
                        color = c.muted,
                        modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                    )
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun ChatContentPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        ChatContent(
            state =
                ChatUiState(
                    loading = false,
                    messages =
                        listOf(
                            ChatMessage(1, ChatRole.User, "What is two plus two?"),
                            ChatMessage(2, ChatRole.Assistant, "**Four.** Two plus two is four."),
                        ),
                ),
            onComposerChange = {},
            onSend = {},
            onStop = {},
            onRetry = {},
            onNewChat = {},
            onPickPhoto = {},
            onRemovePhoto = {},
            onMic = {},
        )
    }
}
