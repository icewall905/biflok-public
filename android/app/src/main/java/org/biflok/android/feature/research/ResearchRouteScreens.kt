package org.biflok.android.feature.research

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

const val DEFAULT_REPORT_POLL_INTERVAL_MILLIS = 4_000L

/**
 * Polls a running report until it reaches a terminal status. Used as the fallback when live
 * SSE events are unavailable or disconnected. Runs in the caller's coroutine so leaving the
 * composition or lifecycle stops it.
 */
suspend fun pollReportWhileRunning(
    intervalMillis: Long,
    pollDispatcher: CoroutineDispatcher = Dispatchers.Default,
    currentStatus: () -> String?,
    onPoll: suspend () -> Unit,
) {
    while (isRunningResearchStatus(currentStatus().orEmpty())) {
        withContext(pollDispatcher) { delay(intervalMillis) }
        if (!isRunningResearchStatus(currentStatus().orEmpty())) return
        onPoll()
    }
}

/** Stateful entry points for navigation: collects ViewModel state and debounced SSE events. */
@Composable
fun ResearchListRouteScreen(
    viewModel: ResearchListViewModel,
    onOpenReport: (Int) -> Unit,
    modifier: Modifier = Modifier,
    startWithNewSheet: Boolean = false,
) {
    val state by viewModel.state.collectAsState()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            viewModel.refreshEvents().collect { viewModel.onLiveEvent() }
        }
    }
    ResearchListScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onRetry = viewModel::retry,
        onLoadMore = viewModel::loadMore,
        onOpenReport = onOpenReport,
        onCreate = viewModel::createReport,
        onDismissActionError = viewModel::dismissActionError,
        modifier = modifier,
        startWithNewSheet = startWithNewSheet,
    )
}

@Composable
fun ResearchReportRouteScreen(
    viewModel: ResearchReportViewModel,
    onDeleted: () -> Unit,
    modifier: Modifier = Modifier,
    pollIntervalMillis: Long = DEFAULT_REPORT_POLL_INTERVAL_MILLIS,
    pollDispatcher: CoroutineDispatcher = Dispatchers.Default,
) {
    val state by viewModel.state.collectAsState()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            viewModel.refreshEvents().collect { event -> viewModel.onLiveEvent(event) }
        }
    }
    val status = state.report?.status?.ifBlank { "queued" } ?: ""
    val running = isRunningResearchStatus(status)
    LaunchedEffect(viewModel, lifecycleOwner, running, pollIntervalMillis, pollDispatcher) {
        if (!running) return@LaunchedEffect
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            pollReportWhileRunning(
                intervalMillis = pollIntervalMillis,
                pollDispatcher = pollDispatcher,
                currentStatus = {
                    val report = viewModel.state.value.report
                    if (report == null) null else report.status.ifBlank { "queued" }
                },
                onPoll = { viewModel.refresh() },
            )
        }
    }
    ResearchReportScreen(
        state = state,
        onRetry = viewModel::retry,
        onRefresh = viewModel::refresh,
        onCancel = viewModel::cancelReport,
        onDelete = { viewModel.deleteReport(onDeleted) },
        modifier = modifier,
    )
}
