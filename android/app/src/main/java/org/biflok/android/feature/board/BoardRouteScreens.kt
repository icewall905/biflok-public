package org.biflok.android.feature.board

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle

/**
 * Stateful entry points for navigation: they collect the ViewModel state and subscribe to the
 * debounced SSE board events only while the screen is at least STARTED.
 */
@Composable
fun ForumsRouteScreen(
    viewModel: ForumsViewModel,
    onOpenForum: (String) -> Unit,
    modifier: Modifier = Modifier,
    onOpenMessages: (() -> Unit)? = null,
) {
    val state by viewModel.state.collectAsState()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            viewModel.refreshEvents().collect { viewModel.onLiveEvent() }
        }
    }
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            // Coming back from a conversation re-reads the badge, as does a new message.
            viewModel.loadUnreadMessages()
            viewModel.messageEvents().collect { viewModel.loadUnreadMessages() }
        }
    }
    ForumsScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onOpenForum = onOpenForum,
        modifier = modifier,
        onOpenMessages = onOpenMessages,
    )
}

@Composable
fun ThreadListRouteScreen(
    viewModel: ThreadListViewModel,
    isAdmin: Boolean,
    onOpenThread: (Int) -> Unit,
    modifier: Modifier = Modifier,
    onThreadCreated: (Int) -> Unit = onOpenThread,
) {
    val state by viewModel.state.collectAsState()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            viewModel.refreshEvents().collect { viewModel.onLiveEvent() }
        }
    }
    ThreadListScreen(
        state = state,
        isAdmin = isAdmin,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onLoadMore = viewModel::loadMore,
        onOpenThread = onOpenThread,
        onCreateThread = { forum, topic, body, onCreated ->
            viewModel.createThread(forum, topic, body, onCreated = onCreated)
        },
        onDismissActionError = viewModel::dismissActionError,
        modifier = modifier,
        onThreadCreated = onThreadCreated,
    )
}

@Composable
fun ThreadRouteScreen(
    viewModel: ThreadViewModel,
    isAdmin: Boolean,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.state.collectAsState()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            viewModel.refreshEvents().collect { event -> viewModel.onLiveEvent(event) }
        }
    }
    ThreadScreen(
        state = state,
        isAdmin = isAdmin,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onReply = { body, replyTo, onSent -> viewModel.reply(body, replyTo, onSent) },
        onReact = { postId, emoji -> viewModel.react(postId, emoji) },
        onHide = { postId, reason -> viewModel.hidePost(postId, reason) },
        onDismissActionError = viewModel::dismissActionError,
        modifier = modifier,
        serverOrigin = viewModel.serverOrigin,
    )
}
