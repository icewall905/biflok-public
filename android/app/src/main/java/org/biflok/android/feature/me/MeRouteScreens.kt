package org.biflok.android.feature.me

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.lifecycle.viewmodel.compose.viewModel
import org.biflok.android.core.AppContainer

/** Stateful entry points for the navigation graph's feature:me region. */
@Composable
fun RemindersRouteScreen(
    container: AppContainer,
    modifier: Modifier = Modifier,
    startWithNewReminder: Boolean = false,
    onStartConsumed: () -> Unit = {},
) {
    val factory = remember(container) { RemindersViewModel.factory(container) }
    val viewModel: RemindersViewModel = viewModel(factory = factory)
    LaunchedEffect(startWithNewReminder) {
        if (startWithNewReminder) {
            viewModel.openDraft()
            onStartConsumed()
        }
    }
    RemindersRouteScreen(viewModel = viewModel, modifier = modifier)
}

@Composable
fun RemindersRouteScreen(
    viewModel: RemindersViewModel,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.uiState.collectAsState()
    RemindersScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onAcknowledge = viewModel::acknowledge,
        onSnooze = viewModel::snooze,
        onPauseSchedule = viewModel::pauseSchedule,
        onResumeSchedule = viewModel::resumeSchedule,
        onNewReminder = viewModel::openDraft,
        onDeleteSchedule = viewModel::deleteSchedule,
        modifier = modifier,
    )
    state.draft?.let { draft ->
        NewReminderSheet(
            draft = draft,
            onMessageChange = viewModel::onDraftMessageChange,
            onWhenChange = viewModel::onDraftWhenChange,
            onSave = viewModel::saveDraft,
            onDismiss = viewModel::closeDraft,
        )
    }
}

@Composable
fun MemoriesRouteScreen(
    container: AppContainer,
    modifier: Modifier = Modifier,
    startWithNewMemory: Boolean = false,
    onStartConsumed: () -> Unit = {},
) {
    val factory = remember(container) { MemoriesViewModel.factory(container) }
    val viewModel: MemoriesViewModel = viewModel(factory = factory)
    LaunchedEffect(startWithNewMemory) {
        if (startWithNewMemory) {
            viewModel.openDraft()
            onStartConsumed()
        }
    }
    MemoriesRouteScreen(viewModel = viewModel, modifier = modifier)
}

@Composable
fun MemoriesRouteScreen(
    viewModel: MemoriesViewModel,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.uiState.collectAsState()
    MemoriesScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onSelectTab = viewModel::selectTab,
        onApprove = viewModel::approve,
        onReject = viewModel::reject,
        onForget = viewModel::forget,
        onAddMemory = viewModel::openDraft,
        modifier = modifier,
    )
    state.draft?.let { draft ->
        NewMemorySheet(
            draft = draft,
            onChange = viewModel::onDraftChange,
            onSave = viewModel::saveDraft,
            onDismiss = viewModel::closeDraft,
        )
    }
}
