package org.biflok.android.feature.mailtriage

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MailTriageActivityScreen(
    state: MailTriageActivityUiState,
    onSelectDecision: (String?) -> Unit,
    onSelectCategory: (String?) -> Unit,
    onSearchChange: (String) -> Unit,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onLoadMore: () -> Unit,
    onRetryLoadMore: () -> Unit,
    modifier: Modifier = Modifier,
    onOpenItem: (Long) -> Unit = {},
    onBackToOverview: () -> Unit = {},
    onSelectTab: (MailTab) -> Unit = {},
) {
    val listState = rememberLazyListState()
    val atEnd by remember {
        derivedStateOf {
            val last =
                listState.layoutInfo.visibleItemsInfo
                    .lastOrNull()
                    ?.index ?: -1
            val total = listState.layoutInfo.totalItemsCount
            total > 0 && last >= total - 2
        }
    }
    LaunchedEffect(atEnd, state.nextCursor, state.items.size) {
        if (atEnd && state.nextCursor != null && !state.loading && !state.loadingMore) onLoadMore()
    }
    PullToRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = onRefresh,
        modifier = modifier.fillMaxSize().testTag("mailtriage_activity_screen"),
    ) {
        // The header and the filters always stay, so a search or filter can be changed or cleared
        // while the new query loads or after it failed.
        LazyColumn(
            state = listState,
            modifier = Modifier.fillMaxSize().testTag("mailtriage_activity"),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            // The Mail screen's top tabs (04 §4.6); this is Activity.
            item(key = "tabs") {
                MailTopTabs(selected = MailTab.Activity, onSelect = onSelectTab)
            }
            item(key = "header") {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(
                            text = "Mail",
                            style = MaterialTheme.typography.headlineMedium,
                        )
                        TextButton(
                            onClick = onBackToOverview,
                            modifier = Modifier.testTag("mailtriage_back_to_overview"),
                        ) {
                            Text("Overview")
                        }
                    }
                    // With no rows the error block below shows the message; this row is for a
                    // failed refresh over rows that are still here.
                    if (state.error != null && state.items.isNotEmpty()) {
                        Row(
                            modifier = Modifier.fillMaxWidth().testTag("mailtriage_activity_inline_error"),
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
            item(key = "filters") {
                Filters(
                    state = state,
                    onSelectDecision = onSelectDecision,
                    onSelectCategory = onSelectCategory,
                    onSearchChange = onSearchChange,
                )
            }
            when {
                state.loading -> {
                    item(key = "loading") {
                        LoadingList(
                            modifier = Modifier.testTag("mailtriage_activity_loading"),
                            rows = 5,
                        )
                    }
                }
                state.error != null && state.items.isEmpty() -> {
                    item(key = "error") {
                        ErrorState(
                            message = state.error,
                            onRetry = onRetry,
                            modifier = Modifier.testTag("mailtriage_activity_error"),
                        )
                    }
                }
                state.items.isEmpty() -> {
                    item(key = "empty") {
                        EmptyState(
                            title = "Nothing handled yet",
                            message =
                                if (state.decision != null || state.category != null || state.search.isNotBlank()) {
                                    "No mail matches these filters."
                                } else {
                                    "Postmaster's decisions will show up here."
                                },
                            actionLabel = "Refresh",
                            onAction = onRefresh,
                            modifier = Modifier.testTag("mailtriage_activity_empty"),
                        )
                    }
                }
                else -> {
                    items(state.items, key = { it.id }) { item ->
                        ActivityItemRow(item = item, onClick = { onOpenItem(item.id) })
                    }
                    if (state.nextCursor != null) {
                        item(key = "more") {
                            Column(
                                modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp),
                                horizontalAlignment = Alignment.CenterHorizontally,
                            ) {
                                if (state.loadingMore) {
                                    Text(
                                        text = "Loading more…",
                                        style = MaterialTheme.typography.bodySmall,
                                        modifier = Modifier.testTag("mailtriage_activity_loading_more"),
                                    )
                                }
                                if (state.loadMoreError != null) {
                                    Text(
                                        text = state.loadMoreError,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.error,
                                        modifier = Modifier.testTag("mailtriage_activity_load_more_error"),
                                    )
                                    TextButton(
                                        onClick = onRetryLoadMore,
                                        modifier = Modifier.testTag("mailtriage_activity_load_more_retry"),
                                    ) {
                                        Text("Try again")
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Filters(
    state: MailTriageActivityUiState,
    onSelectDecision: (String?) -> Unit,
    onSelectCategory: (String?) -> Unit,
    onSearchChange: (String) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        OutlinedTextField(
            value = state.search,
            onValueChange = onSearchChange,
            modifier = Modifier.fillMaxWidth().testTag("mailtriage_search"),
            singleLine = true,
            label = { Text("Search mail") },
            placeholder = { Text("Sender or subject") },
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
        )
        Text(
            text = "Decision",
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            FilterChip(
                selected = state.decision == null,
                onClick = { onSelectDecision(null) },
                label = { Text("All") },
                modifier = Modifier.testTag("mailtriage_decision_all"),
            )
            MAIL_TRIAGE_DECISIONS.forEach { decision ->
                FilterChip(
                    selected = state.decision == decision,
                    onClick = { onSelectDecision(if (state.decision == decision) null else decision) },
                    label = { Text(decisionDisplay(decision).label) },
                    modifier = Modifier.testTag("mailtriage_decision_$decision"),
                )
            }
        }
        // Fixed 04 §4.4 categories: the row never loses its chips, so a filter can always be cleared
        // even when the current search or category returns nothing.
        Text(
            text = "Category",
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            FilterChip(
                selected = state.category == null,
                onClick = { onSelectCategory(null) },
                label = { Text("All") },
                modifier = Modifier.testTag("mailtriage_category_all"),
            )
            MAIL_TRIAGE_CATEGORIES.forEach { category ->
                FilterChip(
                    selected = state.category == category,
                    onClick = { onSelectCategory(if (state.category == category) null else category) },
                    label = { Text(categoryLabel(category)) },
                    modifier = Modifier.testTag("mailtriage_category_$category"),
                )
            }
        }
    }
}

@Composable
private fun ActivityItemRow(
    item: ItemSummaryDto,
    onClick: () -> Unit,
) {
    val decision = decisionDisplay(item.decision)
    Card(
        modifier =
            Modifier
                .fillMaxWidth()
                .clickable(onClick = onClick)
                .testTag("mailtriage_item_${item.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = item.subject?.ifBlank { null } ?: "(No subject)",
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                if (item.receivedAt != null) RelativeTime(timestamp = item.receivedAt)
            }
            Text(
                text = senderLabel(item.fromName, item.fromAddr).ifBlank { "Unknown sender" },
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                StatePill(
                    label = decision.label,
                    tone = decision.tone,
                    modifier = Modifier.testTag("mailtriage_item_decision_${item.id}"),
                )
                StatePill(label = categoryLabel(item.category))
                if (item.decision != "pending" && item.decision != "skipped") {
                    StatePill(label = actionLabel(item.action))
                }
                if (item.corrected) {
                    StatePill(
                        label = "Corrected",
                        tone = StatePillTone.Waiting,
                        modifier = Modifier.testTag("mailtriage_item_corrected_${item.id}"),
                    )
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun MailTriageActivityScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MailTriageActivityScreen(
            state =
                MailTriageActivityUiState(
                    loading = false,
                    items =
                        listOf(
                            ItemSummaryDto(
                                id = 9001,
                                receivedAt = "2026-12-19T11:58:00Z",
                                fromName = "Ada",
                                fromAddr = "ada@example.net",
                                subject = "Lunch on Friday?",
                                decision = "important",
                                category = "personal",
                                action = "notified",
                            ),
                        ),
                ),
            onSelectDecision = {},
            onSelectCategory = {},
            onSearchChange = {},
            onRefresh = {},
            onRetry = {},
            onLoadMore = {},
            onRetryLoadMore = {},
        )
    }
}
