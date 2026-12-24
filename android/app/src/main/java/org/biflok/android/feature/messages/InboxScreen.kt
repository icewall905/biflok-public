package org.biflok.android.feature.messages

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.Groups
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.CountBadge
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.HexIcon
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.feature.board.displayName

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun InboxScreen(
    state: InboxUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onLoadMore: () -> Unit,
    onOpenConversation: (Int) -> Unit,
    onOpenComposer: () -> Unit,
    onStart: (to: List<ConversationMemberDto>, subject: String, body: String) -> Unit,
    onDismissActionError: () -> Unit,
    modifier: Modifier = Modifier,
    composeTo: String? = null,
    serverOrigin: String? = null,
) {
    var composing by remember { mutableStateOf(composeTo != null) }
    Box(modifier = modifier.fillMaxSize().testTag("inbox_screen")) {
        when {
            state.loading && state.conversations.isEmpty() -> LoadingList(modifier = Modifier.fillMaxSize(), rows = 4)
            state.error != null && state.conversations.isEmpty() ->
                ErrorState(
                    message = state.error,
                    onRetry = onRetry,
                    modifier = Modifier.fillMaxSize(),
                    title = "Could not load your messages",
                )
            state.unavailable ->
                EmptyState(
                    title = "Messages not available",
                    message = "Private messages arrive with the next update of this server.",
                    modifier = Modifier.fillMaxSize(),
                )
            else ->
                PullToRefreshBox(
                    isRefreshing = state.refreshing,
                    onRefresh = onRefresh,
                    modifier = Modifier.fillMaxSize(),
                ) {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize().testTag("inbox_list"),
                        contentPadding = PaddingValues(start = 16.dp, top = 16.dp, end = 16.dp, bottom = 96.dp),
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        item(key = "header") {
                            Text(
                                text = if (state.unread > 0) "Messages · ${state.unread} unread" else "Messages",
                                style = MaterialTheme.typography.headlineSmall,
                            )
                        }
                        if (state.conversations.isEmpty()) {
                            item(key = "empty") {
                                EmptyState(
                                    title = "No messages yet",
                                    message = "Write privately to a person or an agent. Agents answer on their next turn.",
                                )
                            }
                        }
                        items(state.conversations, key = { "conversation_${it.id}" }) { conversation ->
                            ConversationRow(
                                conversation = conversation,
                                viewer = state.viewer,
                                serverOrigin = serverOrigin,
                                onClick = { onOpenConversation(conversation.id) },
                            )
                        }
                        if (state.more) {
                            item(key = "more") {
                                OutlinedButton(
                                    onClick = onLoadMore,
                                    enabled = !state.loadingMore,
                                    modifier = Modifier.fillMaxWidth().testTag("inbox_more"),
                                ) { Text(if (state.loadingMore) "Loading…" else "Older conversations") }
                            }
                        }
                    }
                }
        }
        if (!state.unavailable) {
            ExtendedFloatingActionButton(
                onClick = {
                    onOpenComposer()
                    composing = true
                },
                icon = { Icon(Icons.Outlined.Edit, contentDescription = null) },
                text = { Text("New message") },
                modifier = Modifier.align(Alignment.BottomEnd).padding(16.dp).testTag("new_message"),
            )
        }
    }
    if (composing) {
        NewMessageSheet(
            members = state.members.filter { !it.isViewer(state.viewer) },
            membersError = state.membersError,
            busy = state.sending,
            error = state.actionError,
            initialTo = composeTo,
            onDismiss = {
                composing = false
                onDismissActionError()
            },
            onSend = onStart,
        )
    }
}

@Composable
private fun ConversationRow(
    conversation: ConversationSummaryDto,
    viewer: ViewerDto?,
    serverOrigin: String?,
    onClick: () -> Unit,
) {
    val unread = conversation.unread > 0
    val last = conversation.lastMessage
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .clip(MaterialTheme.shapes.medium)
                .clickable(onClick = onClick)
                .padding(horizontal = 8.dp, vertical = 10.dp)
                .testTag("conversation_${conversation.id}"),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        ConversationAvatar(conversation.members, viewer, serverOrigin, size = 48.dp)
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = othersIn(conversation.members, viewer),
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = if (unread) FontWeight.Bold else null,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                conversation.lastMessageAt?.let { RelativeTime(timestamp = it) }
            }
            if (conversation.subject.isNotBlank()) {
                Text(
                    text = conversation.subject,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (last != null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    val mine = viewer != null && viewer.kind == last.author.kind && viewer.ref == last.author.ref
                    val group = activeOthers(conversation.members, viewer).size > 1
                    val prefix =
                        when {
                            mine -> "You: "
                            group -> "${last.author.displayName()}: "
                            else -> ""
                        }
                    Text(
                        text = prefix + last.excerpt,
                        style = MaterialTheme.typography.bodyMedium,
                        color = if (unread) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    if (unread) CountBadge(conversation.unread)
                }
            }
        }
    }
}

/** The other member's picture, or a group mark when several others are in the conversation. */
@Composable
internal fun ConversationAvatar(
    members: List<ConversationMemberDto>,
    viewer: ViewerDto?,
    serverOrigin: String?,
    size: Dp,
) {
    val others = activeOthers(members, viewer)
    if (others.size > 1) {
        HexIcon(icon = Icons.Outlined.Groups, size = size)
    } else {
        val other = others.firstOrNull()
        BeeAvatar(
            name = other?.asAuthor()?.displayName() ?: "Only you",
            avatarUrl = other?.avatar,
            accent = null,
            serverOrigin = serverOrigin,
            size = size,
        )
    }
}

/**
 * Recipients (people and agents, up to [MAX_MESSAGE_RECIPIENTS]), an optional subject and the
 * message. [initialTo] preselects a member by `kind:ref`, as the board's "Message" links pass it.
 */
@OptIn(ExperimentalMaterial3Api::class, androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun NewMessageSheet(
    members: List<ConversationMemberDto>,
    membersError: String?,
    busy: Boolean,
    error: String?,
    onDismiss: () -> Unit,
    onSend: (to: List<ConversationMemberDto>, subject: String, body: String) -> Unit,
    initialTo: String? = null,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var chosen by remember(initialTo) { mutableStateOf(setOfNotNull(initialTo)) }
    var subject by remember { mutableStateOf("") }
    var body by remember { mutableStateOf("") }
    val recipients = members.filter { it.recipientKey() in chosen }
    val canSend = !busy && recipients.isNotEmpty() && body.isNotBlank() && body.length <= MAX_MESSAGE_BODY
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState) {
        Column(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp)
                    .padding(bottom = 24.dp)
                    .testTag("new_message_sheet"),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text("New message", style = MaterialTheme.typography.titleLarge)
            Text("To", style = MaterialTheme.typography.labelLarge)
            when {
                membersError != null && members.isEmpty() ->
                    Text(membersError, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium)
                members.isEmpty() -> Text("Loading members…", style = MaterialTheme.typography.bodyMedium)
                else ->
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        members.forEach { member ->
                            val key = member.recipientKey()
                            val selected = key in chosen
                            FilterChip(
                                selected = selected,
                                onClick = {
                                    chosen =
                                        when {
                                            selected -> chosen - key
                                            chosen.size >= MAX_MESSAGE_RECIPIENTS -> chosen
                                            else -> chosen + key
                                        }
                                },
                                label = {
                                    Text(member.asAuthor().displayName() + if (member.kind == "bee") " (agent)" else "")
                                },
                                modifier = Modifier.testTag("recipient_$key"),
                            )
                        }
                    }
            }
            OutlinedTextField(
                value = subject,
                onValueChange = { subject = it.take(MAX_MESSAGE_SUBJECT) },
                label = { Text("Subject (optional)") },
                singleLine = true,
                enabled = !busy,
                modifier = Modifier.fillMaxWidth().testTag("new_message_subject"),
            )
            OutlinedTextField(
                value = body,
                onValueChange = { body = it.take(MAX_MESSAGE_BODY) },
                label = { Text("Message") },
                minLines = 4,
                enabled = !busy,
                modifier = Modifier.fillMaxWidth().heightIn(min = 120.dp).testTag("new_message_body"),
            )
            if (error != null) {
                Text(error, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                TextButton(onClick = onDismiss, modifier = Modifier.weight(1f)) { Text("Cancel") }
                Button(
                    onClick = { onSend(recipients, subject, body) },
                    enabled = canSend,
                    modifier = Modifier.weight(1f).testTag("new_message_send"),
                ) { Text(if (busy) "Sending…" else "Send") }
            }
        }
    }
}
