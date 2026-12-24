package org.biflok.android.feature.chat

import android.graphics.BitmapFactory
import android.util.Base64
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AddPhotoAlternate
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Image
import androidx.compose.material.icons.outlined.Mic
import androidx.compose.material.icons.outlined.Stop
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.biflok.android.core.ui.theme.LocalBiflokColors

@Composable
fun ChatComposer(
    state: ChatUiState,
    onComposerChange: (String) -> Unit,
    onSend: () -> Unit,
    onStop: () -> Unit,
    onPickPhoto: () -> Unit,
    onRemovePhoto: (Int) -> Unit,
    onMic: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val canSend =
        !state.streaming &&
            !state.loading &&
            !state.recording &&
            !state.transcribing &&
            !state.photoBusy &&
            (state.composerText.isNotBlank() || state.pendingImages.isNotEmpty())
    val line = LocalBiflokColors.current.line
    Surface(
        modifier =
            modifier
                .fillMaxWidth()
                .drawWithContent {
                    drawContent()
                    drawLine(line, Offset(0f, 0f), Offset(size.width, 0f), strokeWidth = 1.dp.toPx())
                }.testTag("chat_composer"),
        color = MaterialTheme.colorScheme.surfaceContainerLow.copy(alpha = 0.92f),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (state.pendingImages.isNotEmpty()) {
                Row(
                    modifier =
                        Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    state.pendingImages.forEachIndexed { index, dataUrl ->
                        Box(modifier = Modifier.size(72.dp)) {
                            PhotoThumbnail(
                                dataUrl = dataUrl,
                                contentDescription = "Picture ${index + 1} to send",
                                modifier =
                                    Modifier
                                        .size(72.dp)
                                        .clip(RoundedCornerShape(10.dp)),
                            )
                            IconButton(
                                onClick = { onRemovePhoto(index) },
                                enabled = !state.streaming,
                                modifier =
                                    Modifier
                                        .align(Alignment.TopEnd)
                                        .size(48.dp)
                                        .testTag("chat_remove_photo_$index"),
                            ) {
                                Icon(
                                    imageVector = Icons.Outlined.Close,
                                    contentDescription = "Remove picture ${index + 1}",
                                    modifier = Modifier.size(20.dp),
                                )
                            }
                        }
                    }
                }
            }
            if (state.photoError != null) {
                Text(
                    text = state.photoError,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.testTag("chat_photo_error"),
                )
            }
            if (state.micError != null) {
                Text(
                    text = state.micError,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.testTag("chat_mic_error"),
                )
            }
            if (state.photoBusy) {
                LinearProgressIndicator(
                    modifier = Modifier.fillMaxWidth().testTag("chat_photo_busy"),
                )
            }
            OutlinedTextField(
                value = state.composerText,
                onValueChange = onComposerChange,
                enabled = !state.streaming && !state.loading,
                placeholder = { Text("Message Biflok…") },
                maxLines = 4,
                shape = MaterialTheme.shapes.extraLarge,
                colors =
                    OutlinedTextFieldDefaults.colors(
                        unfocusedContainerColor = LocalBiflokColors.current.field,
                        focusedContainerColor = LocalBiflokColors.current.field,
                        unfocusedBorderColor = LocalBiflokColors.current.line,
                    ),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                keyboardActions =
                    KeyboardActions(
                        onSend = {
                            if (canSend) onSend()
                        },
                    ),
                modifier = Modifier.fillMaxWidth().testTag("chat_input"),
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                IconButton(
                    onClick = onPickPhoto,
                    enabled =
                        !state.streaming &&
                            !state.loading &&
                            !state.photoBusy &&
                            state.pendingImages.size < MAX_CHAT_PHOTOS,
                    modifier = Modifier.testTag("chat_attach"),
                ) {
                    Icon(
                        imageVector = Icons.Outlined.AddPhotoAlternate,
                        contentDescription = "Add picture",
                    )
                }
                IconButton(
                    onClick = onMic,
                    enabled =
                        !state.streaming &&
                            !state.loading &&
                            !state.transcribing &&
                            !state.photoBusy,
                    modifier = Modifier.testTag("chat_mic"),
                ) {
                    Icon(
                        imageVector =
                            if (state.recording) {
                                Icons.Outlined.Stop
                            } else {
                                Icons.Outlined.Mic
                            },
                        contentDescription = micDescription(state),
                    )
                }
                if (state.transcribing) {
                    Text(
                        text = "Transcribing…",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(start = 4.dp),
                    )
                }
                Spacer(modifier = Modifier.weight(1f))
                if (state.streaming) {
                    Button(
                        onClick = onStop,
                        colors =
                            ButtonDefaults.buttonColors(
                                containerColor = MaterialTheme.colorScheme.error,
                                contentColor = MaterialTheme.colorScheme.onError,
                            ),
                        modifier = Modifier.testTag("chat_stop"),
                    ) {
                        Text("Stop")
                    }
                } else {
                    Button(
                        onClick = onSend,
                        enabled = canSend,
                        modifier = Modifier.testTag("chat_send"),
                    ) {
                        Text("Send")
                    }
                }
            }
        }
    }
}

internal fun micDescription(state: ChatUiState): String =
    when {
        state.transcribing -> "Transcribing your message…"
        state.recording -> "Stop recording"
        else -> "Record a message"
    }

@Composable
fun PhotoThumbnail(
    dataUrl: String,
    contentDescription: String,
    modifier: Modifier = Modifier,
) {
    val bitmap by
        produceState<ImageBitmap?>(initialValue = null, dataUrl) {
            value =
                withContext(Dispatchers.Default) {
                    decodeDataUrl(dataUrl)
                }
        }
    val image = bitmap
    if (image != null) {
        Image(
            bitmap = image,
            contentDescription = contentDescription,
            contentScale = ContentScale.Crop,
            modifier = modifier,
        )
    } else {
        Box(
            modifier = modifier.background(MaterialTheme.colorScheme.surfaceVariant),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                imageVector = Icons.Outlined.Image,
                contentDescription = contentDescription,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

internal fun decodeDataUrl(dataUrl: String): ImageBitmap? {
    if (!dataUrl.startsWith("data:")) return null
    val comma = dataUrl.indexOf(',')
    if (comma < 0) return null
    val payload = dataUrl.substring(comma + 1)
    val bytes =
        runCatching {
            Base64.decode(payload, Base64.DEFAULT)
        }.getOrNull() ?: return null
    if (bytes.isEmpty()) return null
    val bitmap =
        runCatching {
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
        }.getOrNull() ?: return null
    return bitmap.asImageBitmap()
}
