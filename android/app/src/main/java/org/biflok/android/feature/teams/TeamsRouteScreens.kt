package org.biflok.android.feature.teams

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier

@Composable
fun TeamsRouteScreen(
    viewModel: TeamsViewModel,
    onOpenTeam: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.state.collectAsState()
    TeamsScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onOpenTeam = onOpenTeam,
        modifier = modifier,
        serverOrigin = viewModel.serverOrigin,
    )
}

@Composable
fun TeamDetailRouteScreen(
    viewModel: TeamDetailViewModel,
    onOpenRun: (Long) -> Unit,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.state.collectAsState()
    LaunchedEffect(state.startedRunId) {
        val runId = state.startedRunId ?: return@LaunchedEffect
        viewModel.consumeStartedRun()
        onOpenRun(runId)
    }
    TeamDetailScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onRetryAction = viewModel::retryAction,
        onStartTeam = viewModel::startTeam,
        onDismissActionError = viewModel::dismissActionError,
        modifier = modifier,
        serverOrigin = viewModel.serverOrigin,
    )
}

@Composable
fun TeamRunRouteScreen(
    viewModel: TeamRunViewModel,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.state.collectAsState()
    DisposableEffect(viewModel) {
        viewModel.onScreenEntered()
        onDispose { viewModel.onScreenLeft() }
    }
    TeamRunScreen(
        state = state,
        onRetry = viewModel::retry,
        onRetryAction = viewModel::retryAction,
        onCancelRun = viewModel::cancelRun,
        modifier = modifier,
        serverOrigin = viewModel.serverOrigin,
    )
}
