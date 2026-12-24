package org.biflok.android.feature.health

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch
import org.biflok.android.core.ui.MarkdownText
import org.biflok.android.feature.chat.PhotoDownscaler

data class HealthChatActions(
    val onInputChange: (String) -> Unit = {},
    val onSend: () -> Unit = {},
    val onPickPhoto: () -> Unit = {},
    val onRemovePhoto: (Int) -> Unit = {},
)

@Composable
fun HealthChatScreen(
    viewModel: HealthChatViewModel,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.uiState.collectAsState()
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val picker =
        rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
            if (uri != null) {
                scope.launch {
                    PhotoDownscaler.load(context, uri).fold(
                        onSuccess = { viewModel.addPhoto(it.dataUrl) },
                        onFailure = {
                            viewModel.onPhotoError(it.message?.takeIf { m -> m.isNotBlank() } ?: "That picture could not be attached.")
                        },
                    )
                }
            }
        }
    HealthChatScreen(
        state = state,
        actions =
            HealthChatActions(
                onInputChange = viewModel::onInputChange,
                onSend = viewModel::send,
                onPickPhoto = { picker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)) },
                onRemovePhoto = viewModel::removePhoto,
            ),
        modifier = modifier,
    )
}

@Composable
fun HealthChatScreen(
    state: HealthChatUiState,
    actions: HealthChatActions,
    modifier: Modifier = Modifier,
) {
    val t = MaterialTheme.typography
    val c = MaterialTheme.colorScheme
    val scroll = rememberScrollState()
    val last = state.messages.lastOrNull()
    Column(modifier.fillMaxSize().testTag("health_chat_screen")) {
        Column(
            modifier =
                Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .verticalScroll(scroll)
                    .padding(16.dp)
                    .testTag("health_chat_messages"),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (state.messages.isEmpty() && !state.streaming && state.error == null) {
                Text("Ask Hale about your health.", style = t.bodyMedium, modifier = Modifier.testTag("health_chat_empty"))
            }
            state.messages.forEach { message ->
                val streamingHere = state.streaming && message.id == last?.id && !message.fromUser
                Column(
                    modifier =
                        Modifier.fillMaxWidth().testTag(
                            if (message.fromUser) "health_chat_bubble_user" else "health_chat_bubble_assistant",
                        ),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(
                        if (message.fromUser) "You" else "Hale",
                        style = t.labelSmall,
                        color = if (message.fromUser) c.onSurfaceVariant else c.primary,
                    )
                    when {
                        message.fromUser -> Text(message.text, style = t.bodyLarge)
                        message.text.isNotEmpty() ->
                            MarkdownText(
                                markdown = message.text,
                                modifier = Modifier.testTag("health_chat_markdown"),
                            )
                        streamingHere -> Text("Thinking…", style = t.bodySmall, color = c.onSurfaceVariant)
                    }
                }
            }
            state.error?.let { Text(it, style = t.bodyMedium, color = c.error, modifier = Modifier.testTag("health_chat_error")) }
        }
        Column(Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            if (state.pendingImages.isNotEmpty()) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    state.pendingImages.forEachIndexed { index, _ ->
                        TextButton(
                            onClick = { actions.onRemovePhoto(index) },
                            enabled = !state.streaming,
                            modifier = Modifier.testTag("health_chat_remove_photo_$index"),
                        ) { Text("Remove picture ${index + 1}") }
                    }
                }
            }
            OutlinedTextField(
                value = state.input,
                onValueChange = actions.onInputChange,
                enabled = !state.streaming,
                placeholder = { Text("Message Hale…") },
                maxLines = 4,
                modifier = Modifier.fillMaxWidth().testTag("health_chat_input"),
            )
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                TextButton(
                    onClick = actions.onPickPhoto,
                    enabled = !state.streaming && state.pendingImages.size < MAX_HEALTH_IMAGES,
                    modifier = Modifier.testTag("health_chat_attach"),
                ) { Text("Picture") }
                Button(
                    onClick = actions.onSend,
                    enabled = !state.streaming && (state.input.isNotBlank() || state.pendingImages.isNotEmpty()),
                    modifier = Modifier.testTag("health_chat_send"),
                ) { Text("Send") }
            }
        }
    }
}
