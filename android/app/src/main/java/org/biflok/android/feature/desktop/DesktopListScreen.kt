package org.biflok.android.feature.desktop

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Computer
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme

const val DESKTOP_EMPTY_MESSAGE = "Desktop Bee isn't running on any PC."

internal fun modeLabel(mode: String): String = mode.ifBlank { "idle" }.replaceFirstChar { it.uppercase() }

internal fun modeTone(mode: String): StatePillTone =
    when (mode.lowercase()) {
        "driving" -> StatePillTone.Working
        "asking" -> StatePillTone.Waiting
        "watching" -> StatePillTone.Info
        else -> StatePillTone.Idle
    }

internal fun pcTitle(item: SessionItem): String {
    val owner = item.personName.ifBlank { item.person.ifBlank { "Someone" } }
    val device = item.deviceName?.trim().orEmpty()
    return if (device.isEmpty()) "$owner's PC" else "$owner's $device"
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DesktopListScreen(
    state: DesktopListUiState,
    onRefresh: () -> Unit,
    onOpen: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    PullToRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = onRefresh,
        modifier = modifier.fillMaxSize().testTag("desktop_list_screen"),
    ) {
        when {
            state.loading && state.items.isEmpty() ->
                LoadingList(modifier = Modifier.testTag("desktop_loading"))
            state.error != null && state.items.isEmpty() ->
                Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    ErrorState(
                        message = state.error,
                        onRetry = onRefresh,
                        modifier = Modifier.fillMaxWidth().testTag("desktop_error"),
                    )
                }
            state.items.isEmpty() ->
                Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    EmptyState(
                        title = "No PCs",
                        message = DESKTOP_EMPTY_MESSAGE,
                        icon = Icons.Outlined.Computer,
                        actionLabel = "Refresh",
                        onAction = onRefresh,
                        modifier = Modifier.testTag("desktop_empty"),
                    )
                }
            else ->
                LazyColumn(
                    contentPadding = PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                    modifier = Modifier.fillMaxSize(),
                ) {
                    items(state.items, key = { it.id }) { item ->
                        DesktopSessionCard(item = item, me = state.me, onOpen = { onOpen(item.id) })
                    }
                }
        }
    }
}

@Composable
private fun DesktopSessionCard(
    item: SessionItem,
    me: String?,
    onOpen: () -> Unit,
) {
    val others = item.isOthers(me)
    Card(
        modifier =
            Modifier
                .fillMaxWidth()
                .alpha(if (others) 0.55f else 1f)
                .clickable(role = Role.Button, onClickLabel = "Open", onClick = onOpen)
                .testTag("desktop_card_${item.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = pcTitle(item),
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.weight(1f),
                )
                if (item.busy) StatePill(label = "Busy", tone = StatePillTone.Working)
                StatePill(label = modeLabel(item.mode), tone = modeTone(item.mode))
            }
            Text(
                text = listOfNotNull(item.platform.ifBlank { null }, item.activeApp).joinToString(" · "),
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                text = item.controlText(me),
                style = MaterialTheme.typography.labelLarge,
                color = if (item.controllable && !others) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.testTag("desktop_control_${item.id}"),
            )
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun DesktopListScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        DesktopListScreen(
            state =
                DesktopListUiState(
                    loading = false,
                    me = "hugo",
                    items =
                        listOf(
                            SessionItem(
                                "a",
                                "hugo",
                                "Hugo",
                                "kde-wayland",
                                "0.1.0",
                                "2026-12-17T09:00:00Z",
                                "idle",
                                true,
                                true,
                                false,
                                "firefox",
                            ),
                            SessionItem(
                                "b",
                                "ava",
                                "Ava",
                                "windows",
                                "0.1.0",
                                "2026-12-17T09:00:00Z",
                                "driving",
                                true,
                                false,
                                true,
                                null,
                            ),
                        ),
                ),
            onRefresh = {},
            onOpen = {},
        )
    }
}
