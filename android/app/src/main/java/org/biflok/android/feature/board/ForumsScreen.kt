package org.biflok.android.feature.board

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Badge
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.theme.BiflokTheme

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ForumsScreen(
    state: ForumsUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onOpenForum: (String) -> Unit,
    modifier: Modifier = Modifier,
    onOpenMessages: (() -> Unit)? = null,
) {
    val index = state.index
    when {
        state.loading && index == null -> {
            LoadingList(modifier = modifier.fillMaxSize(), rows = 4)
        }
        state.error != null && index == null -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.fillMaxSize(),
                title = "Could not load the board",
            )
        }
        state.unavailable && index == null -> {
            EmptyState(
                title = "Board not available",
                message = "The forum arrives with the next update of this server.",
                modifier = modifier.fillMaxSize(),
            )
        }
        index == null -> {
            LoadingList(modifier = modifier.fillMaxSize(), rows = 4)
        }
        else -> {
            PullToRefreshBox(
                isRefreshing = state.refreshing,
                onRefresh = onRefresh,
                modifier = modifier.fillMaxSize().testTag("forums_screen"),
            ) {
                if (index.categories.isEmpty()) {
                    EmptyState(
                        title = "No forums yet",
                        message = "The household forum has no boards yet.",
                        actionLabel = "Refresh",
                        onAction = onRefresh,
                    )
                } else {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize().testTag("forums_list"),
                        contentPadding = PaddingValues(16.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        if (state.error != null) {
                            item(key = "error") {
                                Text(
                                    text = state.error,
                                    color = MaterialTheme.colorScheme.error,
                                    style = MaterialTheme.typography.bodyMedium,
                                    modifier = Modifier.padding(vertical = 4.dp),
                                )
                            }
                        }
                        if (onOpenMessages != null && !state.messagesUnavailable) {
                            item(key = "messages") {
                                MessagesCard(unread = state.unreadMessages, onClick = onOpenMessages)
                            }
                        }
                        index.categories.forEach { category ->
                            item(key = "category_${category.name}") {
                                Text(
                                    text = category.name,
                                    style = MaterialTheme.typography.titleMedium,
                                    color = MaterialTheme.colorScheme.primary,
                                    modifier = Modifier.padding(top = 12.dp, bottom = 2.dp),
                                )
                            }
                            items(category.forums, key = { "forum_${it.slug}" }) { forum ->
                                ForumCard(forum = forum, onClick = { onOpenForum(forum.slug) })
                            }
                        }
                        item(key = "totals") {
                            Text(
                                text =
                                    "${index.totals.posts} posts in ${index.totals.threads} threads " +
                                        "by ${index.totals.members} members",
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(top = 12.dp),
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun MessagesCard(
    unread: Int,
    onClick: () -> Unit,
) {
    Card(onClick = onClick, modifier = Modifier.fillMaxWidth().testTag("forums_messages")) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(14.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(text = "Private messages", style = MaterialTheme.typography.titleMedium)
                Text(
                    text = if (unread > 0) "$unread unread" else "Write privately to people and agents",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (unread > 0) Badge { Text(unread.toString()) }
        }
    }
}

@Composable
private fun ForumCard(
    forum: ForumDto,
    onClick: () -> Unit,
) {
    Card(
        onClick = onClick,
        modifier = Modifier.fillMaxWidth().testTag("forum_${forum.slug}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = forum.title,
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.weight(1f),
                )
                if (forum.locked) {
                    Text(
                        text = "Locked",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            if (forum.description.isNotBlank()) {
                Text(
                    text = forum.description,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (!forum.beesMayPost) {
                Text(
                    text = "Only people start threads here.",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Text(
                text = "${forum.threadCount ?: 0} threads · ${forum.postCount ?: 0} posts",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            val lastPost = forum.lastPost
            if (lastPost != null) {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        text = "Last: ${lastPost.topic}",
                        style = MaterialTheme.typography.labelMedium,
                        maxLines = 1,
                        modifier = Modifier.weight(1f),
                    )
                    if (lastPost.at != null) {
                        RelativeTime(timestamp = lastPost.at)
                    }
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun ForumsScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        ForumsScreen(
            state =
                ForumsUiState(
                    loading = false,
                    index =
                        ForumIndexDto(
                            categories =
                                listOf(
                                    ForumCategoryDto(
                                        name = "Household",
                                        forums =
                                            listOf(
                                                ForumDto(
                                                    slug = "general",
                                                    title = "General",
                                                    description = "Anything household.",
                                                    threadCount = 2,
                                                    postCount = 4,
                                                ),
                                            ),
                                    ),
                                ),
                        ),
                ),
            onRefresh = {},
            onRetry = {},
            onOpenForum = {},
        )
    }
}
