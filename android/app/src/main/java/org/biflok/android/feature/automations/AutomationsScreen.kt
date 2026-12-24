package org.biflok.android.feature.automations

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.theme.BiflokTheme

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AutomationsScreen(
    state: AutomationsUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onAutomationClick: (String) -> Unit,
    modifier: Modifier = Modifier,
    serverUrl: String? = null,
) {
    val origin = remember(serverUrl) { automationServerOrigin(serverUrl) }
    PullToRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = onRefresh,
        modifier = modifier.fillMaxSize().testTag("automations_screen"),
    ) {
        when {
            state.loading && state.automations.isEmpty() -> {
                LoadingList(
                    modifier = Modifier.testTag("automations_loading"),
                    rows = 4,
                )
            }
            state.error != null && state.automations.isEmpty() -> {
                ErrorState(
                    message = state.error,
                    onRetry = onRetry,
                    modifier = Modifier.testTag("automations_error"),
                )
            }
            else -> {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    item(key = "header") {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(
                                text = "Automations",
                                style = MaterialTheme.typography.headlineMedium,
                            )
                            if (state.error != null) {
                                Row(
                                    modifier = Modifier.fillMaxWidth().testTag("automations_inline_error"),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                ) {
                                    Text(
                                        text = state.error,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.error,
                                        modifier = Modifier.weight(1f),
                                    )
                                    TextButton(onClick = onRetry) { Text("Retry") }
                                }
                            }
                        }
                    }
                    if (state.automations.isEmpty()) {
                        item(key = "empty") {
                            EmptyState(
                                title = "No automations yet",
                                message = "Automations created in the console will show up here.",
                                actionLabel = "Refresh",
                                onAction = onRefresh,
                                modifier = Modifier.testTag("automations_empty"),
                            )
                        }
                    } else {
                        items(state.automations, key = { it.id }) { automation ->
                            AutomationCard(
                                automation = automation,
                                serverOrigin = origin,
                                onClick = { onAutomationClick(automation.id.toString()) },
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AutomationCard(
    automation: AutomationDto,
    serverOrigin: String?,
    onClick: () -> Unit,
) {
    val status = automationStatusDisplay(automation.status)
    Card(
        modifier =
            Modifier
                .fillMaxWidth()
                .clickable(onClick = onClick)
                .testTag("automation_card_${automation.id}"),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            horizontalArrangement = Arrangement.spacedBy(12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            BeeAvatar(
                name = automation.beeId,
                avatarUrl = null,
                accent = null,
                serverOrigin = serverOrigin,
                size = 44.dp,
            )
            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = automation.title.ifBlank { "Untitled automation" },
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    StatePill(
                        label = status.label,
                        tone = status.tone,
                        modifier = Modifier.testTag("automation_status_${automation.id}"),
                    )
                }
                Text(
                    text = triggerWords(automation.trigger),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = automation.beeId.ifBlank { "No bee" },
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    if (automation.lastRunAt != null) {
                        val outcome = lastOutcomeDisplay(automation)
                        StatePill(
                            label = outcome.label,
                            tone = outcome.tone,
                            modifier = Modifier.testTag("automation_outcome_${automation.id}"),
                        )
                        RelativeTime(timestamp = automation.lastRunAt)
                    } else {
                        Text(
                            text = "Never run",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun AutomationsScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        AutomationsScreen(
            state =
                AutomationsUiState(
                    loading = false,
                    automations =
                        listOf(
                            AutomationDto(
                                id = 11,
                                title = "Release watch",
                                beeId = "scout",
                                status = "active",
                                trigger = AutomationTriggerDto(type = "schedule", rrule = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"),
                                lastRunAt = "2026-12-16T17:05:00Z",
                                lastOutcome = "success",
                            ),
                        ),
                ),
            onRefresh = {},
            onRetry = {},
            onAutomationClick = {},
        )
    }
}
