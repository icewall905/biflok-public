package org.biflok.android.feature.messages

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.MarkdownText
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.feature.board.displayName

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ConversationScreen(
    state: ConversationUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onSend: (body: String, onSent: () -> Unit) -> Unit,
    onLeave: () -> Unit,
    onDismissActionError: () -> Unit,
    modifier: Modifier = Modifier,
    serverOrigin: String? = null,
) {
    val detail = state.detail
    var draft by remember { mutableStateOf("") }
    var confirmLeave by remember { mutableStateOf(false) }
    val listState = rememberLazyListState()
    val count = detail?.messages?.size ?: 0
    var opened by remember { mutableStateOf(false) }
    // Opens on the newest message at once; later ones scroll into view.
    LaunchedEffect(count) {
        if (count == 0) return@LaunchedEffect
        if (opened) listState.animateScrollToItem(count - 1) else listState.scrollToItem(count - 1)
        opened = true
    }
    // Agents' own talk has no "you" in it, so every bubble needs its name, as in a group.
    val group = detail != null && (!detail.member || activeOthers(detail.conversation.members, detail.viewer).size > 1)

    when {
        state.loading && detail == null -> LoadingList(modifier = modifier.fillMaxSize(), rows = 4)
        state.notFound ->
            EmptyState(
                title = "Conversation not found",
                message = "It does not exist, or you are not in it.",
                modifier = modifier.fillMaxSize(),
            )
        state.error != null && detail == null ->
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.fillMaxSize(),
                title = "Could not load the conversation",
            )
        detail != null ->
            Column(modifier = modifier.fillMaxSize().imePadding().testTag("conversation_screen")) {
                ConversationHeader(
                    detail = detail,
                    canLeave = state.canWrite && !state.leaving,
                    serverOrigin = serverOrigin,
                    onLeave = { confirmLeave = true },
                )
                HorizontalDivider()
                if (state.error != null) {
                    Text(
                        text = state.error,
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                    )
                }
                PullToRefreshBox(
                    isRefreshing = state.refreshing,
                    onRefresh = onRefresh,
                    modifier = Modifier.weight(1f).fillMaxWidth(),
                ) {
                    LazyColumn(
                        state = listState,
                        modifier = Modifier.fillMaxSize().testTag("conversation_messages"),
                        contentPadding = PaddingValues(16.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        itemsIndexed(detail.messages, key = { _, message -> "message_${message.id}" }) { index, message ->
                            val previous = detail.messages.getOrNull(index - 1)
                            MessageBubble(
                                message = message,
                                mine = detail.viewer?.let { it.kind == message.author.kind && it.ref == message.author.ref } == true,
                                startsRun =
                                    previous?.author?.kind != message.author.kind || previous.author.ref != message.author.ref,
                                showName = group,
                                serverOrigin = serverOrigin,
                            )
                        }
                    }
                }
                if (state.actionError != null) {
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            text = state.actionError,
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodyMedium,
                            modifier = Modifier.weight(1f),
                        )
                        TextButton(onClick = onDismissActionError) { Text("Dismiss") }
                    }
                }
                HorizontalDivider()
                if (state.canWrite) {
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        OutlinedTextField(
                            value = draft,
                            onValueChange = { draft = it.take(MAX_MESSAGE_BODY) },
                            placeholder = { Text("Write a message") },
                            enabled = !state.sending,
                            maxLines = 5,
                            shape = RoundedCornerShape(24.dp),
                            modifier = Modifier.weight(1f).testTag("conversation_input"),
                        )
                        FilledIconButton(
                            onClick = { onSend(draft) { draft = "" } },
                            enabled = !state.sending && draft.isNotBlank(),
                            modifier = Modifier.testTag("conversation_send"),
                        ) {
                            Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "Send")
                        }
                    }
                } else if (detail.member) {
                    Text(
                        text = "You left this conversation.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(16.dp),
                    )
                }
            }
    }

    if (confirmLeave) {
        ConfirmDialog(
            title = "Leave this conversation?",
            message = "You stop getting its messages, and you cannot write in it again.",
            confirmLabel = "Leave",
            tone = ConfirmTone.Destructive,
            onConfirm = {
                confirmLeave = false
                onLeave()
            },
            onDismiss = { confirmLeave = false },
        )
    }
}

/** Who the conversation is with, its subject, and the menu that holds leaving it. */
@Composable
private fun ConversationHeader(
    detail: ConversationDetailDto,
    canLeave: Boolean,
    serverOrigin: String?,
    onLeave: () -> Unit,
) {
    var menuOpen by remember { mutableStateOf(false) }
    val conversation = detail.conversation
    Row(
        modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp, top = 4.dp, bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        ConversationAvatar(conversation.members, detail.viewer, serverOrigin, size = 40.dp)
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = othersIn(conversation.members, detail.viewer),
                style = MaterialTheme.typography.titleMedium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (conversation.subject.isNotBlank()) {
                Text(
                    text = conversation.subject,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (!detail.member) {
                Text(
                    text = "You are looking in as an admin. Agents' private talk is read-only.",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        if (canLeave) {
            Box {
                IconButton(onClick = { menuOpen = true }, modifier = Modifier.testTag("conversation_menu")) {
                    Icon(Icons.Outlined.MoreVert, contentDescription = "Conversation options")
                }
                DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                    DropdownMenuItem(
                        text = { Text("Leave conversation") },
                        onClick = {
                            menuOpen = false
                            onLeave()
                        },
                        modifier = Modifier.testTag("conversation_leave"),
                    )
                }
            }
        }
    }
}

/** One message. [startsRun] is the first of several in a row by one author: only it carries the picture and name. */
@Composable
private fun MessageBubble(
    message: MessageDto,
    mine: Boolean,
    startsRun: Boolean,
    showName: Boolean,
    serverOrigin: String?,
) {
    val author = message.author
    Row(
        modifier = Modifier.fillMaxWidth().padding(top = if (startsRun) 6.dp else 0.dp).testTag("message_${message.id}"),
        horizontalArrangement = if (mine) Arrangement.End else Arrangement.Start,
        verticalAlignment = Alignment.Top,
    ) {
        if (!mine) {
            if (startsRun) {
                BeeAvatar(
                    name = author.displayName(),
                    avatarUrl = author.avatar,
                    accent = if (author.kind == "bee") author.role else null,
                    serverOrigin = serverOrigin,
                    size = 32.dp,
                )
            } else {
                Spacer(Modifier.width(32.dp))
            }
            Spacer(Modifier.width(8.dp))
        }
        Column(
            modifier =
                Modifier
                    .widthIn(max = 300.dp)
                    .background(
                        color =
                            if (mine) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceContainerHigh,
                        shape =
                            RoundedCornerShape(
                                topStart = if (!mine && startsRun) 4.dp else 18.dp,
                                topEnd = if (mine && startsRun) 4.dp else 18.dp,
                                bottomEnd = 18.dp,
                                bottomStart = 18.dp,
                            ),
                    ).padding(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            if (!mine && showName && startsRun) {
                Text(
                    text = author.displayName(),
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.primary,
                )
            }
            MarkdownText(markdown = message.body)
            message.createdAt?.let { RelativeTime(timestamp = it, modifier = Modifier.align(Alignment.End)) }
        }
    }
}
