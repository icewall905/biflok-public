package org.biflok.android.feature.pets

import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier

/** Stateful entry points for navigation; the ViewModels own list, detail and chat state. */
@Composable
fun PetsRouteScreen(
    viewModel: PetsViewModel,
    onOpenPet: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.uiState.collectAsState()
    PetsScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onOpenPet = onOpenPet,
        modifier = modifier,
        serverOrigin = viewModel.serverOrigin,
    )
}

@Composable
fun PetDetailRouteScreen(
    viewModel: PetDetailViewModel,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.uiState.collectAsState()
    PetDetailScreen(
        state = state,
        onRetry = viewModel::retry,
        onComposerChange = viewModel::onComposerChange,
        onSend = viewModel::send,
        onRetryChat = viewModel::retryChat,
        modifier = modifier,
        serverOrigin = viewModel.serverOrigin,
    )
}
