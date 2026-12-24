package org.biflok.android.feature.me

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors
import java.time.Instant

private data class PendingMemoryConfirm(
    val memory: MemoryDto,
    val action: MemoryAction,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MemoriesScreen(
    state: MemoriesUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onSelectTab: (MemoryTab) -> Unit,
    onApprove: (MemoryDto) -> Unit,
    onReject: (MemoryDto) -> Unit,
    onForget: (MemoryDto) -> Unit,
    modifier: Modifier = Modifier,
    now: Instant = Instant.now(),
    onAddMemory: (() -> Unit)? = null,
) {
    var pendingConfirm by remember { mutableStateOf<PendingMemoryConfirm?>(null) }

    pendingConfirm?.let { pending ->
        val isForget = pending.action == MemoryAction.Forget
        ConfirmDialog(
            title = if (isForget) "Forget this memory?" else "Reject this memory?",
            message =
                if (isForget) {
                    "Biflok stops using it and removes it from your memories."
                } else {
                    "It stays out of the way and won't be used in replies."
                },
            confirmLabel = if (isForget) "Forget it" else "Reject it",
            tone = ConfirmTone.Destructive,
            onConfirm = {
                pendingConfirm = null
                if (isForget) onForget(pending.memory) else onReject(pending.memory)
            },
            onDismiss = { pendingConfirm = null },
        )
    }

    Box(modifier = modifier.fillMaxSize()) {
        Column(
            modifier = Modifier.fillMaxSize().testTag("memories_screen"),
        ) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 16.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    text = "Memories",
                    style = MaterialTheme.typography.headlineMedium,
                )
                Text(
                    text = "What Biflok remembers about you, and what is waiting for your review.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            TabRow(
                selectedTabIndex = state.tab.ordinal,
                modifier = Modifier.testTag("memories_tabs"),
                containerColor = Color.Transparent,
                divider = { HorizontalDivider(color = LocalBiflokColors.current.line) },
            ) {
                MemoryTab.entries.forEach { tab ->
                    Tab(
                        selected = state.tab == tab,
                        onClick = { onSelectTab(tab) },
                        text = { Text(tab.label) },
                        modifier = Modifier.testTag("memories_tab_${tab.name.lowercase()}"),
                    )
                }
            }
            Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
                when {
                    state.loading && state.memories.isEmpty() -> {
                        LoadingList(
                            modifier = Modifier.testTag("memories_loading"),
                            rows = 3,
                        )
                    }
                    state.error != null && state.memories.isEmpty() -> {
                        ErrorState(
                            message = state.error,
                            onRetry = onRetry,
                            modifier = Modifier.testTag("memories_error"),
                        )
                    }
                    else -> {
                        PullToRefreshBox(
                            isRefreshing = state.refreshing,
                            onRefresh = onRefresh,
                            modifier = Modifier.fillMaxSize(),
                        ) {
                            LazyColumn(
                                modifier = Modifier.fillMaxSize().testTag("memories_list"),
                                contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 16.dp, bottom = 96.dp),
                                verticalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                item(key = "notices") {
                                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                        if (state.error != null) {
                                            Row(
                                                modifier = Modifier.fillMaxWidth().testTag("memories_inline_error"),
                                                verticalAlignment = Alignment.CenterVertically,
                                                horizontalArrangement = Arrangement.SpaceBetween,
                                            ) {
                                                Text(
                                                    text = state.error,
                                                    style = MaterialTheme.typography.bodySmall,
                                                    color = MaterialTheme.colorScheme.error,
                                                    modifier = Modifier.weight(1f),
                                                )
                                                TextButton(
                                                    onClick = onRetry,
                                                    modifier = Modifier.testTag("memories_inline_error_retry"),
                                                ) { Text("Retry") }
                                            }
                                        }
                                        if (state.notice != null) {
                                            Text(
                                                text = state.notice,
                                                style = MaterialTheme.typography.bodyMedium,
                                                color = MaterialTheme.colorScheme.primary,
                                                modifier = Modifier.testTag("memories_notice"),
                                            )
                                        }
                                        if (state.actionError != null) {
                                            Row(
                                                modifier = Modifier.fillMaxWidth(),
                                                verticalAlignment = Alignment.CenterVertically,
                                                horizontalArrangement = Arrangement.SpaceBetween,
                                            ) {
                                                Text(
                                                    text = state.actionError,
                                                    style = MaterialTheme.typography.bodyMedium,
                                                    color = MaterialTheme.colorScheme.error,
                                                    modifier = Modifier.weight(1f).testTag("memories_action_error"),
                                                )
                                                TextButton(
                                                    onClick = onRetry,
                                                    modifier = Modifier.testTag("memories_action_retry"),
                                                ) { Text("Retry") }
                                            }
                                        }
                                    }
                                }
                                if (state.memories.isEmpty()) {
                                    item(key = "empty") {
                                        val pending = state.tab == MemoryTab.Pending
                                        EmptyState(
                                            title = if (pending) "No suggestions to review" else "No memories yet",
                                            message =
                                                if (pending) {
                                                    "Biflok adds a suggestion here when it learns something worth keeping."
                                                } else {
                                                    "Facts and preferences Biflok keeps about you will show up here."
                                                },
                                            actionLabel = "Refresh",
                                            onAction = onRefresh,
                                            modifier = Modifier.testTag("memories_empty"),
                                        )
                                    }
                                } else {
                                    items(state.memories, key = { it.id }) { memory ->
                                        MemoryCard(
                                            memory = memory,
                                            tab = state.tab,
                                            busy = state.actionMemoryId == memory.id,
                                            enabled = state.action == null,
                                            onApprove = { onApprove(memory) },
                                            onReject = { pendingConfirm = PendingMemoryConfirm(memory, MemoryAction.Reject) },
                                            onForget = { pendingConfirm = PendingMemoryConfirm(memory, MemoryAction.Forget) },
                                            now = now,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        if (onAddMemory != null) {
            ExtendedFloatingActionButton(
                onClick = onAddMemory,
                icon = { Icon(Icons.Outlined.Add, contentDescription = null) },
                text = { Text("Remember") },
                containerColor = MaterialTheme.colorScheme.primary,
                contentColor = MaterialTheme.colorScheme.onPrimary,
                modifier = Modifier.align(Alignment.BottomEnd).padding(16.dp).testTag("memories_add"),
            )
        }
    }
}

@Composable
private fun MemoryCard(
    memory: MemoryDto,
    tab: MemoryTab,
    busy: Boolean,
    enabled: Boolean,
    onApprove: () -> Unit,
    onReject: () -> Unit,
    onForget: () -> Unit,
    now: Instant,
) {
    Card(
        modifier = Modifier.fillMaxWidth().testTag("memory_card_${memory.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(
                text = memory.content,
                style = MaterialTheme.typography.bodyLarge,
                fontWeight = FontWeight.Medium,
            )
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                StatePill(
                    label = memoryCategoryLabel(memory.category),
                    tone = StatePillTone.Info,
                    modifier = Modifier.testTag("memory_category_${memory.id}"),
                )
                if (memory.sensitivity.equals("private", ignoreCase = true)) {
                    StatePill(
                        label = "Private",
                        tone = StatePillTone.Waiting,
                        modifier = Modifier.testTag("memory_sensitivity_${memory.id}"),
                    )
                }
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    text = memorySourceLabel(memory.source),
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (!memory.updatedAt.isNullOrBlank()) {
                    RelativeTime(timestamp = memory.updatedAt, now = now)
                }
            }
            if (tab == MemoryTab.Pending) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Button(
                        onClick = onApprove,
                        enabled = enabled && !busy,
                        modifier = Modifier.heightIn(min = 48.dp).testTag("memory_approve_${memory.id}"),
                    ) {
                        Text(if (busy) "Working…" else "Approve")
                    }
                    OutlinedButton(
                        onClick = onReject,
                        enabled = enabled && !busy,
                        modifier = Modifier.heightIn(min = 48.dp).testTag("memory_reject_${memory.id}"),
                    ) {
                        Text("Reject")
                    }
                }
            } else {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    OutlinedButton(
                        onClick = onForget,
                        enabled = enabled && !busy,
                        modifier = Modifier.heightIn(min = 48.dp).testTag("memory_forget_${memory.id}"),
                    ) {
                        Text(if (busy) "Working…" else "Forget")
                    }
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun MemoriesScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MemoriesScreen(
            state =
                MemoriesUiState(
                    loading = false,
                    memories =
                        listOf(
                            MemoryDto(
                                id = 101,
                                category = "preference",
                                content = "Prefers tea over coffee in the afternoon.",
                                status = "active",
                                source = "learned",
                                sensitivity = "private",
                                updatedAt = "2026-12-16T07:30:00Z",
                            ),
                        ),
                ),
            onRefresh = {},
            onRetry = {},
            onSelectTab = {},
            onApprove = {},
            onReject = {},
            onForget = {},
        )
    }
}
