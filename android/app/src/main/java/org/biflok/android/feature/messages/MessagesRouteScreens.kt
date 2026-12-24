package org.biflok.android.feature.messages

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle

@Composable
fun InboxRouteScreen(
    viewModel: InboxViewModel,
    onOpenConversation: (Int) -> Unit,
    modifier: Modifier = Modifier,
    composeTo: String? = null,
) {
    val state by viewModel.state.collectAsState()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            // Coming back from a conversation: what was read there is no longer unread here.
            viewModel.onLiveEvent()
            viewModel.refreshEvents().collect { viewModel.onLiveEvent() }
        }
    }
    LaunchedEffect(composeTo) {
        if (composeTo != null) viewModel.loadMembers()
    }
    InboxScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onLoadMore = viewModel::loadMore,
        onOpenConversation = onOpenConversation,
        onOpenComposer = viewModel::loadMembers,
        onStart = { to, subject, body -> viewModel.start(to, subject, body, onStarted = onOpenConversation) },
        onDismissActionError = viewModel::dismissActionError,
        modifier = modifier,
        composeTo = composeTo,
        serverOrigin = viewModel.serverOrigin,
    )
}

@Composable
fun ConversationRouteScreen(
    viewModel: ConversationViewModel,
    onLeft: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.state.collectAsState()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            viewModel.refreshEvents().collect { viewModel.onLiveEvent() }
        }
    }
    ConversationScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onSend = viewModel::send,
        onLeave = { viewModel.leave(onLeft) },
        onDismissActionError = viewModel::dismissActionError,
        modifier = modifier,
        serverOrigin = viewModel.serverOrigin,
    )
}
