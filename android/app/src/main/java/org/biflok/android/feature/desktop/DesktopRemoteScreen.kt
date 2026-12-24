package org.biflok.android.feature.desktop

import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.graphics.Bitmap
import android.view.WindowManager
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.isImeVisible
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.SecureFlagPolicy
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.relativeTime
import org.biflok.android.core.ui.theme.BiflokTheme

/** Callbacks of the Desktop remote screen (one object keeps the composable signature small). */
data class DesktopRemoteActions(
    val onComposerChange: (String) -> Unit = {},
    val onSend: () -> Unit = {},
    val onStop: () -> Unit = {},
    val onLetItDrive: (Boolean) -> Unit = {},
    val onWatch: (Boolean) -> Unit = {},
    val onConfirm: (Boolean) -> Unit = {},
    val onAnswerChange: (String) -> Unit = {},
    val onSendAnswer: () -> Unit = {},
    val onRefreshFrame: () -> Unit = {},
    val onReconnect: () -> Unit = {},
)

internal fun connectionLabel(connection: RemoteConnection): String =
    when (connection) {
        RemoteConnection.Connected -> "Connected"
        RemoteConnection.Connecting, RemoteConnection.Idle -> "Connecting"
        is RemoteConnection.Reconnecting -> "Reconnecting in ${connection.delayMillis / 1000} s"
        is RemoteConnection.Closed -> "Disconnected"
    }

internal fun turnStatusText(turn: RemoteTurn): String =
    when (turn.state) {
        "sending" -> "Sending to the PC…"
        "thinking" -> "Thinking…"
        "acting" -> if (turn.step > 0) "Acting · step ${turn.step}" else "Acting…"
        "waiting_user" -> "Waiting for you"
        else -> turn.state
    }

internal fun stepLine(step: RemoteLogEntry.Step): String {
    val label = step.why?.takeIf { it.isNotBlank() } ?: step.tool
    val suffix = if (step.step > 0) " (step ${step.step})" else ""
    return "$label$suffix"
}

internal fun stepStateSymbol(state: String): String =
    when (state) {
        "done" -> "✓"
        "failed" -> "✕"
        "declined" -> "⊘"
        else -> "⚙"
    }

internal fun Context.findActivity(): Activity? {
    var current: Context? = this
    while (current is ContextWrapper) {
        if (current is Activity) return current
        current = current.baseContext
    }
    return null
}

/** Sets FLAG_SECURE on the hosting window while [content] is shown (no screenshots of the PC). */
@Composable
fun SecureWindow(content: @Composable () -> Unit) {
    val activity = LocalContext.current.findActivity()
    DisposableEffect(activity) {
        val window = activity?.window
        window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        onDispose { window?.clearFlags(WindowManager.LayoutParams.FLAG_SECURE) }
    }
    content()
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun DesktopRemoteScreen(
    state: DesktopRemoteUiState,
    frame: Bitmap?,
    actions: DesktopRemoteActions,
    modifier: Modifier = Modifier,
) {
    val remote = state.remote
    val session = state.session
    Column(modifier = modifier.fillMaxSize().imePadding().testTag("desktop_remote_screen")) {
        RemoteHeader(state)
        val closed = remote.connection as? RemoteConnection.Closed
        if (closed != null && closed.code != RemoteCloseCodes.NORMAL) {
            NoticeCard(
                text = closed.reason,
                actionLabel = "Reconnect",
                onAction = actions.onReconnect,
                tag = "remote_closed",
            )
        }
        val readOnly = state.readOnlyReason
        if (readOnly != null) {
            NoticeCard(text = readOnly, tag = "remote_read_only")
        }
        // While typing, the screen preview gives its room to the turn log and the text box.
        if ((session == null || !session.isOthers(remote.person)) && !WindowInsets.isImeVisible) {
            FramePreview(
                frame = frame,
                remoteFrame = remote.frame,
                refreshEnabled = state.refreshEnabled && state.canControl && state.connected,
                showRefresh = state.canControl,
                onRefresh = actions.onRefreshFrame,
            )
        }
        TurnLog(state = remote, modifier = Modifier.weight(1f).fillMaxWidth())
        remote.confirm?.let { confirm ->
            ConfirmCard(confirm = confirm, enabled = state.canControl && state.connected, onConfirm = actions.onConfirm)
        }
        remote.ask?.let { ask ->
            AskCard(
                ask = ask,
                answer = state.answer,
                enabled = state.canControl && state.connected,
                onAnswerChange = actions.onAnswerChange,
                onSend = actions.onSendAnswer,
            )
        }
        if (state.canControl) {
            Controls(state = state, actions = actions)
        }
    }
}

@Composable
private fun RemoteHeader(state: DesktopRemoteUiState) {
    val session = state.session
    Row(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text =
                if (session != null) {
                    "${pcTitle(session)} · ${session.platform}"
                } else {
                    "Desktop Bee"
                },
            style = MaterialTheme.typography.titleMedium,
            modifier = Modifier.weight(1f).testTag("remote_title"),
        )
        session?.let { StatePill(label = modeLabel(it.mode), tone = modeTone(it.mode), modifier = Modifier.testTag("remote_mode")) }
        val label = connectionLabel(state.remote.connection)
        val color =
            when (state.remote.connection) {
                RemoteConnection.Connected -> Color(0xFF2E7D32)
                is RemoteConnection.Closed -> MaterialTheme.colorScheme.error
                else -> Color(0xFFF9A825)
            }
        Box(
            modifier =
                Modifier
                    .size(12.dp)
                    .clip(CircleShape)
                    .background(color)
                    .semantics { contentDescription = label }
                    .testTag("remote_connection_dot"),
        )
    }
}

@Composable
private fun NoticeCard(
    text: String,
    tag: String,
    actionLabel: String? = null,
    onAction: () -> Unit = {},
) {
    Card(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp).testTag(tag),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.secondaryContainer),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(text = text, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
            if (actionLabel != null) {
                TextButton(onClick = onAction) { Text(actionLabel) }
            }
        }
    }
}

@Composable
private fun FramePreview(
    frame: Bitmap?,
    remoteFrame: RemoteFrame?,
    refreshEnabled: Boolean,
    showRefresh: Boolean,
    onRefresh: () -> Unit,
) {
    var fullscreen by remember { mutableStateOf(false) }
    Column(modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp)) {
        Box(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .aspectRatio(16f / 9f)
                    .clip(MaterialTheme.shapes.medium)
                    .background(MaterialTheme.colorScheme.surfaceVariant),
            contentAlignment = Alignment.Center,
        ) {
            when {
                remoteFrame?.private == true ->
                    Column(
                        horizontalAlignment = Alignment.CenterHorizontally,
                        modifier = Modifier.testTag("remote_frame_private"),
                    ) {
                        Icon(Icons.Outlined.Lock, contentDescription = null)
                        Text(
                            text = "A private window is open on the PC, so it isn't shown.",
                            style = MaterialTheme.typography.bodyMedium,
                            modifier = Modifier.padding(12.dp),
                        )
                    }
                frame != null ->
                    ZoomableFrame(
                        frame = frame,
                        modifier =
                            Modifier.fillMaxSize().testTag("remote_frame").clickable(onClickLabel = "Full screen") {
                                fullscreen =
                                    true
                            },
                    )
                else ->
                    Text(
                        text = if (showRefresh) "No screen yet. Tap Refresh." else "No screen to show.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("remote_frame_empty"),
                    )
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (showRefresh) {
                TextButton(
                    onClick = onRefresh,
                    enabled = refreshEnabled,
                    modifier = Modifier.testTag("remote_refresh"),
                ) {
                    Icon(Icons.Outlined.Refresh, contentDescription = null)
                    Text("Refresh", modifier = Modifier.padding(start = 4.dp))
                }
            }
            remoteFrame?.let {
                Text(
                    text = relativeTime(it.at),
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
    if (fullscreen && frame != null) {
        Dialog(
            onDismissRequest = { fullscreen = false },
            properties =
                DialogProperties(
                    usePlatformDefaultWidth = false,
                    securePolicy = SecureFlagPolicy.SecureOn,
                ),
        ) {
            Box(
                modifier = Modifier.fillMaxSize().background(Color.Black).testTag("remote_frame_fullscreen"),
                contentAlignment = Alignment.Center,
            ) {
                ZoomableFrame(frame = frame, modifier = Modifier.fillMaxSize())
            }
        }
    }
}

@Composable
private fun ZoomableFrame(
    frame: Bitmap,
    modifier: Modifier = Modifier,
) {
    var scale by remember(frame) { mutableFloatStateOf(1f) }
    var offset by remember(frame) { mutableStateOf(Offset.Zero) }
    val image = remember(frame) { frame.asImageBitmap() }
    Image(
        bitmap = image,
        contentDescription = "PC screen",
        contentScale = ContentScale.Fit,
        modifier =
            modifier
                .pointerInput(frame) {
                    detectTransformGestures { _, pan, zoom, _ ->
                        scale = (scale * zoom).coerceIn(1f, 5f)
                        offset = if (scale == 1f) Offset.Zero else offset + pan
                    }
                }.graphicsLayer {
                    scaleX = scale
                    scaleY = scale
                    translationX = offset.x
                    translationY = offset.y
                },
    )
}

@Composable
private fun TurnLog(
    state: RemoteState,
    modifier: Modifier = Modifier,
) {
    val listState = rememberLazyListState()
    LaunchedEffect(state.revision, state.log.size) {
        if (state.log.isNotEmpty()) listState.animateScrollToItem(state.log.lastIndex)
    }
    Column(modifier = modifier) {
        LazyColumn(
            state = listState,
            modifier =
                Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp)
                    .testTag("remote_log"),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            items(state.log, key = { it.key }) { entry -> LogRow(entry) }
        }
        state.turn?.let { turn ->
            Text(
                text = turnStatusText(turn),
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.primary,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp).testTag("remote_turn_status"),
            )
        }
    }
}

@Composable
private fun LogRow(entry: RemoteLogEntry) {
    when (entry) {
        is RemoteLogEntry.User ->
            Bubble(text = entry.text, mine = true)
        is RemoteLogEntry.Assistant ->
            Bubble(text = entry.text.ifBlank { if (entry.streaming) "…" else "(no reply)" }, mine = false)
        is RemoteLogEntry.Step ->
            Text(
                text = "${stepStateSymbol(entry.state)} ${stepLine(entry)}" + (entry.error?.let { " — $it" } ?: ""),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.testTag("remote_step_${entry.actionId}"),
            )
        is RemoteLogEntry.Notice ->
            Text(
                text = entry.text,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
    }
}

@Composable
private fun Bubble(
    text: String,
    mine: Boolean,
) {
    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = if (mine) Arrangement.End else Arrangement.Start) {
        Text(
            text = text,
            style = MaterialTheme.typography.bodyMedium,
            color = if (mine) MaterialTheme.colorScheme.onPrimaryContainer else MaterialTheme.colorScheme.onSurface,
            modifier =
                Modifier
                    .clip(MaterialTheme.shapes.medium)
                    .background(if (mine) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceVariant)
                    .padding(horizontal = 12.dp, vertical = 8.dp),
        )
    }
}

@Composable
private fun ConfirmCard(
    confirm: PendingConfirm,
    enabled: Boolean,
    onConfirm: (Boolean) -> Unit,
) {
    Card(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp).testTag("remote_confirm"),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer),
    ) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(text = "⚠ ${confirm.text}", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(
                    onClick = { onConfirm(false) },
                    enabled = enabled,
                    modifier = Modifier.testTag("remote_confirm_decline"),
                ) { Text("Decline") }
                Button(
                    onClick = { onConfirm(true) },
                    enabled = enabled,
                    modifier = Modifier.testTag("remote_confirm_allow"),
                ) { Text("Allow") }
            }
        }
    }
}

@Composable
private fun AskCard(
    ask: PendingAsk,
    answer: String,
    enabled: Boolean,
    onAnswerChange: (String) -> Unit,
    onSend: () -> Unit,
) {
    Card(modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp).testTag("remote_ask")) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(text = "? ${ask.question}", style = MaterialTheme.typography.bodyMedium)
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(
                    value = answer,
                    onValueChange = onAnswerChange,
                    enabled = enabled,
                    placeholder = { Text("Your answer") },
                    modifier = Modifier.weight(1f).testTag("remote_ask_field"),
                )
                TextButton(
                    onClick = onSend,
                    enabled = enabled && answer.isNotBlank(),
                    modifier = Modifier.testTag("remote_ask_send"),
                ) { Text("Send") }
            }
        }
    }
}

@Composable
private fun Controls(
    state: DesktopRemoteUiState,
    actions: DesktopRemoteActions,
) {
    val running = state.remote.turnRunning
    Column(modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Let it drive", style = MaterialTheme.typography.labelLarge)
            Switch(
                checked = state.letItDrive,
                onCheckedChange = actions.onLetItDrive,
                enabled = !running,
                modifier = Modifier.testTag("remote_drive"),
            )
            Text("Watch", style = MaterialTheme.typography.labelLarge, modifier = Modifier.padding(start = 8.dp))
            Switch(
                checked = state.watching,
                onCheckedChange = actions.onWatch,
                enabled = state.connected,
                modifier = Modifier.testTag("remote_watch"),
            )
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = state.composer,
                onValueChange = actions.onComposerChange,
                placeholder = { Text("Ask Desktop Bee…") },
                enabled = !running,
                maxLines = 4,
                modifier = Modifier.weight(1f).testTag("remote_composer"),
            )
            if (running) {
                FilledIconButton(
                    onClick = actions.onStop,
                    colors =
                        IconButtonDefaults.filledIconButtonColors(
                            containerColor = MaterialTheme.colorScheme.error,
                            contentColor = MaterialTheme.colorScheme.onError,
                        ),
                    modifier = Modifier.padding(start = 8.dp).size(48.dp).testTag("remote_stop"),
                ) {
                    Icon(Icons.Filled.Stop, contentDescription = "Stop")
                }
            } else {
                FilledIconButton(
                    onClick = actions.onSend,
                    enabled = state.canSend,
                    modifier = Modifier.padding(start = 8.dp).size(48.dp).testTag("remote_send"),
                ) {
                    Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "Send")
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun DesktopRemoteScreenPreview() {
    val session =
        SessionItem("a", "hugo", "Hugo", "kde-wayland", "0.1.0", "2026-12-17T09:00:00Z", "driving", true, true, true, "firefox")
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        DesktopRemoteScreen(
            state =
                DesktopRemoteUiState(
                    sessionId = "a",
                    remote =
                        RemoteState(
                            connection = RemoteConnection.Connected,
                            person = "hugo",
                            session = session,
                            attached = true,
                            turn = RemoteTurn("t", "phone", "acting", 3),
                            log =
                                listOf(
                                    RemoteLogEntry.User("t", "Open Downloads"),
                                    RemoteLogEntry.Step("x", "t", "desktop.click", "Click Downloads", "done", null, 3),
                                ),
                            confirm = PendingConfirm("c", "t", "Delete the file?", "irreversible"),
                        ),
                ),
            frame = null,
            actions = DesktopRemoteActions(),
        )
    }
}
