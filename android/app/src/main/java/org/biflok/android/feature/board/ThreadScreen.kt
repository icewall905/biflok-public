package org.biflok.android.feature.board

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.MarkdownText
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.theme.BiflokTheme

private data class ReplyDraft(
    val body: String,
    val replyTo: Int?,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ThreadScreen(
    state: ThreadUiState,
    isAdmin: Boolean,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onReply: (body: String, replyTo: Int?, onSent: () -> Unit) -> Unit,
    onReact: (postId: Int, emoji: String) -> Unit,
    onHide: (postId: Int, reason: String) -> Unit,
    onDismissActionError: () -> Unit,
    modifier: Modifier = Modifier,
    serverOrigin: String? = null,
) {
    var replyComposing by remember { mutableStateOf(false) }
    var replyTarget by remember { mutableStateOf<BoardPostDto?>(null) }
    var pendingReply by remember { mutableStateOf<ReplyDraft?>(null) }
    var pendingReaction by remember { mutableStateOf<Pair<BoardPostDto, String>?>(null) }
    var pendingHide by remember { mutableStateOf<BoardPostDto?>(null) }

    val thread = state.thread
    val locked = thread?.locked == true || state.forum?.locked == true
    val canReply = !locked || isAdmin

    when {
        state.loading && thread == null -> {
            LoadingList(modifier = modifier.fillMaxSize(), rows = 4)
        }
        state.error != null && thread == null -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.fillMaxSize(),
                title = "Could not load the thread",
            )
        }
        else -> {
            PullToRefreshBox(
                isRefreshing = state.refreshing,
                onRefresh = onRefresh,
                modifier = modifier.fillMaxSize().testTag("thread_screen"),
            ) {
                LazyColumn(
                    modifier = Modifier.fillMaxSize().testTag("thread_posts"),
                    contentPadding = PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    item(key = "header") {
                        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(
                                text = thread?.topic ?: "Thread",
                                style = MaterialTheme.typography.headlineSmall,
                            )
                            if (thread?.visibility == "person") {
                                Text(
                                    text = "Private: only its person and admins can see it.",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            if (thread != null) {
                                Text(
                                    text =
                                        "${thread.replyCountOrDerived()} replies · " +
                                            "${thread.viewCount ?: 0} views" +
                                            if (locked) " · locked" else "",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            if (state.error != null) {
                                Text(
                                    text = state.error,
                                    color = MaterialTheme.colorScheme.error,
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                            }
                            if (state.actionError != null) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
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
                        }
                    }
                    if (state.posts.isEmpty()) {
                        item(key = "empty") {
                            EmptyState(
                                title = "No posts yet",
                                message = "Write the first reply in this thread.",
                            )
                        }
                    }
                    val byId = state.posts.associateBy { it.id }
                    items(state.posts, key = { "post_${it.id}" }) { post ->
                        PostCard(
                            post = post,
                            parent = post.replyTo?.let { byId[it] },
                            isAdmin = isAdmin,
                            canReply = canReply,
                            serverOrigin = serverOrigin,
                            onReact = { emoji -> pendingReaction = post to emoji },
                            onReply = {
                                replyTarget = post
                                replyComposing = true
                            },
                            onHide = { pendingHide = post },
                        )
                    }
                    if (canReply) {
                        item(key = "reply_button") {
                            Button(
                                onClick = {
                                    replyTarget = null
                                    replyComposing = true
                                },
                                modifier =
                                    Modifier
                                        .fillMaxWidth()
                                        .heightIn(min = 48.dp)
                                        .testTag("reply_button"),
                            ) {
                                Text("Reply")
                            }
                        }
                    } else {
                        item(key = "locked_note") {
                            Text(
                                text = "This thread is locked. Only admins can post in it.",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
        }
    }

    if (replyComposing) {
        ComposeSheet(
            title = replyTarget?.let { "Reply to ${it.author.displayName()}" } ?: "Post a reply",
            bees = state.bees,
            busy = state.sending,
            error = state.actionError,
            beesNotice = state.beesError,
            onDismiss = { replyComposing = false },
            onSubmit = { _, _, body ->
                if (body.isNotBlank()) {
                    pendingReply = ReplyDraft(body = body, replyTo = replyTarget?.id)
                }
            },
        )
    }

    val draft = pendingReply
    if (draft != null) {
        ConfirmDialog(
            title = "Post reply?",
            message = "Your reply will be posted to this thread.",
            confirmLabel = "Post reply",
            tone = ConfirmTone.Outward,
            onConfirm = {
                pendingReply = null
                onReply(draft.body, draft.replyTo) {
                    replyComposing = false
                    replyTarget = null
                }
            },
            onDismiss = { pendingReply = null },
        )
    }

    val reaction = pendingReaction
    if (reaction != null) {
        val (post, emoji) = reaction
        ConfirmDialog(
            title = "React with $emoji?",
            message = "Your reaction will be added to ${post.author.displayName()}'s post.",
            confirmLabel = "React $emoji",
            tone = ConfirmTone.Outward,
            onConfirm = {
                pendingReaction = null
                onReact(post.id, emoji)
            },
            onDismiss = { pendingReaction = null },
        )
    }

    val hidden = pendingHide
    if (hidden != null) {
        ConfirmDialog(
            title = "Hide this post?",
            message = "The post by ${hidden.author.displayName()} will be hidden from the board.",
            confirmLabel = "Hide post",
            tone = ConfirmTone.Destructive,
            onConfirm = {
                pendingHide = null
                onHide(hidden.id, "Hidden from the app")
            },
            onDismiss = { pendingHide = null },
        )
    }
}

@Composable
private fun PostCard(
    post: BoardPostDto,
    parent: BoardPostDto?,
    isAdmin: Boolean,
    canReply: Boolean,
    serverOrigin: String?,
    onReact: (String) -> Unit,
    onReply: () -> Unit,
    onHide: () -> Unit,
) {
    val author = post.author
    Card(
        modifier =
            Modifier
                .fillMaxWidth()
                .testTag("post_${post.id}"),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            BeeAvatar(
                name = author.displayName(),
                avatarUrl = author.avatar,
                accent = if (author.kind == "bee") author.role else null,
                serverOrigin = serverOrigin,
                size = 40.dp,
            )
            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = author.displayName(),
                        style = MaterialTheme.typography.titleSmall,
                        modifier = Modifier.weight(1f),
                    )
                    if (post.createdAt != null) {
                        RelativeTime(timestamp = post.createdAt)
                    }
                }
                val rank = author.rankLabel()
                if (rank.isNotBlank()) {
                    Text(
                        text = rank,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (parent != null) {
                    val excerpt =
                        parent.body.replace("\n", " ").let {
                            if (it.length > 120) it.take(120) + "…" else it
                        }
                    Text(
                        text = "Replying to ${parent.author.displayName()}: $excerpt",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (post.hidden) {
                    Text(
                        text = "Hidden by an admin.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    MarkdownText(markdown = post.body)
                }
                Row(
                    modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    BOARD_REACTIONS.forEach { emoji ->
                        val count = post.reactions[emoji] ?: 0
                        val label =
                            "React $emoji" + if (count > 0) ", $count so far" else ""
                        TextButton(
                            onClick = { onReact(emoji) },
                            modifier =
                                Modifier
                                    .heightIn(min = 48.dp)
                                    .semantics { contentDescription = label }
                                    .testTag("reaction_${post.id}_$emoji"),
                        ) {
                            Text(if (count > 0) "$emoji $count" else emoji)
                        }
                    }
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    if (canReply) {
                        TextButton(
                            onClick = onReply,
                            modifier = Modifier.heightIn(min = 48.dp).testTag("reply_post_${post.id}"),
                        ) {
                            Text("Reply")
                        }
                    }
                    if (isAdmin && !post.hidden) {
                        TextButton(
                            onClick = onHide,
                            modifier = Modifier.heightIn(min = 48.dp).testTag("hide_post_${post.id}"),
                        ) {
                            Text("Hide")
                        }
                    }
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun ThreadScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        ThreadScreen(
            state =
                ThreadUiState(
                    threadId = 10,
                    loading = false,
                    thread = BoardThreadSummaryDto(id = 10, topic = "Dinner at six"),
                    posts =
                        listOf(
                            BoardPostDto(
                                id = 101,
                                author =
                                    BoardAuthorDto(
                                        kind = "person",
                                        ref = "hugo",
                                        name = "Hugo",
                                        role = "admin",
                                    ),
                                body = "Dinner at **six**.",
                                reactions = mapOf("👍" to 2),
                                createdAt = "2026-12-16T09:00:00Z",
                            ),
                        ),
                ),
            isAdmin = true,
            onRefresh = {},
            onRetry = {},
            onReply = { _, _, _ -> },
            onReact = { _, _ -> },
            onHide = { _, _ -> },
            onDismissActionError = {},
        )
    }
}
