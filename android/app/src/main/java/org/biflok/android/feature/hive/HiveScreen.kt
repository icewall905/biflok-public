package org.biflok.android.feature.hive

import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.tween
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
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.delay
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme

/** How long a bee takes to glide to its new place. */
private const val FLIGHT_MILLIS = 900

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HiveScreen(
    state: HiveUiState,
    isAdmin: Boolean,
    onRefresh: () -> Unit,
    onFilterChange: (HiveFilter) -> Unit,
    onPauseAll: (Boolean) -> Unit,
    onBeeClick: (String) -> Unit,
    modifier: Modifier = Modifier,
    serverUrl: String? = null,
    eventsClient: EventsClient? = null,
    onAutomationClick: (Long) -> Unit = {},
) {
    var confirmPause by remember { mutableStateOf(false) }
    val origin = remember(serverUrl) { serverOrigin(serverUrl) }
    if (eventsClient != null) {
        HiveEventsEffect(eventsClient = eventsClient, onRefresh = onRefresh)
    }
    var flights by remember { mutableStateOf(emptyMap<String, Flight>()) }
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    if (eventsClient != null) {
        LaunchedEffect(eventsClient) {
            eventsClient.events.collect { event ->
                now = System.currentTimeMillis()
                flights = applyRunEvent(flights, event, now)
            }
        }
    }
    val stage = remember(state.visibleBees, flights, now) { hiveStage(state.visibleBees, flights, now) }
    val busy = !stage[HivePlace.Out].isNullOrEmpty()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(lifecycleOwner, busy) {
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                now = System.currentTimeMillis()
                delay(if (busy) 1_000L else 30_000L)
            }
        }
    }
    if (confirmPause) {
        ConfirmDialog(
            title = "Pause all bees?",
            message = "Running jobs finish, but nothing new starts until you resume.",
            confirmLabel = "Pause all",
            tone = ConfirmTone.Destructive,
            onConfirm = {
                confirmPause = false
                onPauseAll(true)
            },
            onDismiss = { confirmPause = false },
        )
    }

    PullToRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = onRefresh,
        modifier = modifier.fillMaxSize().testTag("hive_screen"),
    ) {
        when {
            state.loading && state.bees.isEmpty() -> {
                LoadingList(rows = 4)
            }
            state.error != null && state.bees.isEmpty() -> {
                ErrorState(
                    message = state.error,
                    onRetry = onRefresh,
                )
            }
            else -> {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                    contentPadding = PaddingValues(bottom = 24.dp),
                ) {
                    item(key = "header") {
                        HiveHeader(
                            state = state,
                            isAdmin = isAdmin,
                            onPauseRequest = { confirmPause = true },
                            onResume = { onPauseAll(false) },
                        )
                    }
                    item(key = "filters") {
                        HiveFilters(
                            selected = state.filter,
                            onSelect = onFilterChange,
                        )
                    }
                    val bees = state.visibleBees
                    if (bees.isEmpty()) {
                        item(key = "empty") {
                            EmptyState(
                                title =
                                    if (state.filter == HiveFilter.All) {
                                        "No bees here yet"
                                    } else {
                                        "No bees match this filter"
                                    },
                                message =
                                    if (state.filter == HiveFilter.All) {
                                        "The hive is quiet. New bees will show up here."
                                    } else {
                                        "Try another filter to see the rest of the hive."
                                    },
                                actionLabel = "Refresh",
                                onAction = onRefresh,
                            )
                        }
                    } else {
                        // Bees keep their own key across the places, so one that leaves or comes home glides there.
                        HivePlace.entries.forEach { place ->
                            val placed = stage[place].orEmpty()
                            val sky = place == HivePlace.Out && state.isAdmin && state.filter == HiveFilter.All
                            if (placed.isEmpty() && !sky) return@forEach
                            item(key = "place_${place.name}") {
                                StageHeading(
                                    place = place,
                                    count = placed.size,
                                    title = if (state.isAdmin) place.title else "Bees",
                                    modifier = Modifier.animateItem(),
                                )
                            }
                            if (placed.isEmpty()) {
                                item(key = "calm") {
                                    CalmLine(
                                        next = nextOut(stage),
                                        paused = state.paused,
                                        now = now,
                                        modifier = Modifier.animateItem(),
                                    )
                                }
                            }
                            items(placed, key = { "bee_${it.bee.id}" }) { item ->
                                StageRow(
                                    placed = item,
                                    serverOrigin = origin,
                                    now = now,
                                    live = state.isAdmin,
                                    onClick = { onBeeClick(item.bee.id) },
                                    onTakeALook = {
                                        val automation = item.bee.automationId
                                        if (automation != null) onAutomationClick(automation) else onBeeClick(item.bee.id)
                                    },
                                    modifier =
                                        Modifier.animateItem(placementSpec = tween(FLIGHT_MILLIS, easing = FastOutSlowInEasing)),
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun HiveHeader(
    state: HiveUiState,
    isAdmin: Boolean,
    onPauseRequest: () -> Unit,
    onResume: () -> Unit,
) {
    Column(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(
                text = "Hive",
                style = MaterialTheme.typography.headlineMedium,
            )
            val status =
                when {
                    state.paused -> StateDisplay("Paused", StatePillTone.Waiting)
                    state.counts.needsYou > 0 -> {
                        val n = state.counts.needsYou
                        StateDisplay("$n need${if (n == 1) "s" else ""} you", StatePillTone.Waiting)
                    }
                    else -> StateDisplay("Colony running", StatePillTone.Working)
                }
            StatePill(label = status.label, tone = status.tone)
        }
        if (state.stale) {
            Text(
                text = "Showing the last update — reconnecting…",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (state.paused) {
            Text(
                text = "Everything is paused. Running jobs finish, but nothing new starts until you resume.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.tertiary,
            )
        }
        if (isAdmin) {
            Row(
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "Pause all bees",
                        style = MaterialTheme.typography.bodyLarge,
                        fontWeight = FontWeight.Medium,
                    )
                    Text(
                        text = if (state.pausing) "Updating…" else "Stop new runs from starting.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Switch(
                    checked = state.paused,
                    onCheckedChange = { next ->
                        if (next) onPauseRequest() else onResume()
                    },
                    enabled = !state.pausing,
                    modifier = Modifier.testTag("pause_all_switch"),
                )
            }
        }
        if (state.pauseError != null) {
            Text(
                text = state.pauseError,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.testTag("pause_error"),
            )
        }
    }
}

@Composable
private fun HiveFilters(
    selected: HiveFilter,
    onSelect: (HiveFilter) -> Unit,
) {
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = 16.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        HiveFilter.entries.forEach { filter ->
            FilterChip(
                selected = selected == filter,
                onClick = { onSelect(filter) },
                label = { Text(filter.label) },
                modifier = Modifier.testTag("hive_filter_${filter.name.lowercase()}"),
            )
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun HiveScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        HiveScreen(
            state =
                HiveUiState(
                    loading = false,
                    isAdmin = true,
                    bees =
                        listOf(
                            HiveBee(
                                id = "scout",
                                name = "Scout",
                                role = "scout",
                                tagline = "Keeps an eye on things",
                                state = "running",
                                text = "Checking releases",
                                mood = "curious",
                                nextRunAt = "2026-12-16T18:00:00Z",
                                automations = 2,
                            ),
                        ),
                ),
            isAdmin = true,
            onRefresh = {},
            onFilterChange = {},
            onPauseAll = {},
            onBeeClick = {},
        )
    }
}
