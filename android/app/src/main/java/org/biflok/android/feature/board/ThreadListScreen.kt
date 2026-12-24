package org.biflok.android.feature.board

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
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.theme.BiflokTheme

private data class NewThreadDraft(
    val forum: String,
    val topic: String,
    val body: String,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ThreadListScreen(
    state: ThreadListUiState,
    isAdmin: Boolean,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onLoadMore: () -> Unit,
    onOpenThread: (Int) -> Unit,
    onCreateThread: (forum: String, topic: String, body: String, onCreated: (Int) -> Unit) -> Unit,
    onDismissActionError: () -> Unit,
    modifier: Modifier = Modifier,
    onThreadCreated: (Int) -> Unit = {},
) {
    var composing by remember { mutableStateOf(false) }
    var pending by remember { mutableStateOf<NewThreadDraft?>(null) }
    val forum = state.forum
    val locked = forum?.locked == true
    val canStartThread = !locked || isAdmin

    when {
        state.loading && state.threads.isEmpty() && forum == null -> {
            LoadingList(modifier = modifier.fillMaxSize(), rows = 4)
        }
        state.error != null && state.threads.isEmpty() && forum == null -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.fillMaxSize(),
                title = "Could not load threads",
            )
        }
        state.unavailable -> {
            EmptyState(
                title = "Forum not found",
                message = "There is no board called ${state.forumSlug}.",
                modifier = modifier.fillMaxSize(),
            )
        }
        else -> {
            PullToRefreshBox(
                isRefreshing = state.refreshing,
                onRefresh = onRefresh,
                modifier = modifier.fillMaxSize().testTag("thread_list_screen"),
            ) {
                LazyColumn(
                    modifier = Modifier.fillMaxSize().testTag("thread_list"),
                    contentPadding = PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    item(key = "header") {
                        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = forum?.title ?: state.forumSlug,
                                        style = MaterialTheme.typography.headlineSmall,
                                    )
                                    if (!forum?.description.isNullOrBlank()) {
                                        Text(
                                            text = forum?.description.orEmpty(),
                                            style = MaterialTheme.typography.bodyMedium,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                    }
                                }
                                if (canStartThread) {
                                    Button(
                                        onClick = { composing = true },
                                        modifier =
                                            Modifier
                                                .heightIn(min = 48.dp)
                                                .testTag("new_thread_button"),
                                    ) {
                                        Text("New thread")
                                    }
                                }
                            }
                            if (locked) {
                                Text(
                                    text =
                                        if (isAdmin) {
                                            "This board is locked. Admins can still start threads."
                                        } else {
                                            "This board is locked. Only admins can start threads."
                                        },
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            if (state.error != null) {
                                Text(
                                    text = state.error,
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.error,
                                )
                            }
                            if (state.actionError != null) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                ) {
                                    Text(
                                        text = state.actionError,
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = MaterialTheme.colorScheme.error,
                                        modifier = Modifier.weight(1f),
                                    )
                                    TextButton(onClick = onDismissActionError) { Text("Dismiss") }
                                }
                            }
                        }
                    }
                    if (state.threads.isEmpty()) {
                        item(key = "empty") {
                            EmptyState(
                                title = "No threads yet",
                                message = "Be the first to start one.",
                                actionLabel = if (canStartThread) "New thread" else null,
                                onAction = if (canStartThread) ({ composing = true }) else null,
                            )
                        }
                    }
                    items(state.threads, key = { "thread_${it.id}" }) { thread ->
                        ThreadRowCard(thread = thread, onClick = { onOpenThread(thread.id) })
                    }
                    if (state.more) {
                        item(key = "more") {
                            TextButton(
                                onClick = onLoadMore,
                                enabled = !state.loadingMore,
                                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                            ) {
                                Text(if (state.loadingMore) "Loading…" else "Older threads")
                            }
                        }
                    }
                }
            }
        }
    }

    if (composing) {
        ComposeSheet(
            title = "New thread in ${forum?.title ?: state.forumSlug}",
            bees = state.bees,
            showTitleField = true,
            forums = state.forums,
            selectedForumSlug = state.forumSlug,
            busy = state.creating,
            error = state.actionError,
            beesNotice = state.beesError,
            forumsError = state.forumsError,
            onDismiss = { composing = false },
            onSubmit = { chosenForum, topic, body ->
                if (topic != null && body.isNotBlank()) {
                    pending =
                        NewThreadDraft(
                            forum = chosenForum ?: state.forumSlug,
                            topic = topic,
                            body = body,
                        )
                }
            },
        )
    }

    val draft = pending
    if (draft != null) {
        ConfirmDialog(
            title = "Post new thread?",
            message = "“${draft.topic}” will be posted to the board.",
            confirmLabel = "Post thread",
            tone = ConfirmTone.Outward,
            onConfirm = {
                pending = null
                onCreateThread(draft.forum, draft.topic, draft.body) { threadId ->
                    composing = false
                    onThreadCreated(threadId)
                }
            },
            onDismiss = { pending = null },
        )
    }
}

@Composable
private fun ThreadRowCard(
    thread: BoardThreadSummaryDto,
    onClick: () -> Unit,
) {
    Card(
        onClick = onClick,
        modifier = Modifier.fillMaxWidth().testTag("thread_${thread.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                if (thread.pinned) {
                    Text(
                        text = "Sticky",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.primary,
                    )
                }
                Text(
                    text = thread.topic,
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.weight(1f),
                )
                if (thread.visibility == "person") {
                    Text(
                        text = "private",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            val starter = thread.startedBy.authorDisplayName()
            Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                Text(
                    text = "by $starter",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (thread.createdAt != null) {
                    RelativeTime(timestamp = thread.createdAt)
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(
                    text = "${thread.replyCountOrDerived()} replies",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Text(
                    text = "${thread.viewCount ?: 0} views",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (thread.lastPostAt != null) {
                    RelativeTime(timestamp = thread.lastPostAt)
                }
            }
            val excerpt = thread.lastPost?.excerpt
            if (!excerpt.isNullOrBlank()) {
                Text(
                    text = excerpt,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 2,
                )
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun ThreadListScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        ThreadListScreen(
            state =
                ThreadListUiState(
                    forumSlug = "general",
                    loading = false,
                    forum = ForumDto(slug = "general", title = "General", description = "Anything."),
                    threads =
                        listOf(
                            BoardThreadSummaryDto(
                                id = 10,
                                topic = "Dinner at six",
                                postCount = 2,
                                replyCount = 1,
                                viewCount = 12,
                                createdAt = "2026-12-16T09:00:00Z",
                                lastPostAt = "2026-12-16T14:30:00Z",
                            ),
                        ),
                ),
            isAdmin = false,
            onRefresh = {},
            onRetry = {},
            onLoadMore = {},
            onOpenThread = {},
            onCreateThread = { _, _, _, _ -> },
            onDismissActionError = {},
        )
    }
}
