package org.biflok.android.feature.turns

import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme

/** The search field's callbacks: nothing is asked of the server until [onSubmit]. */
data class TurnSearchActions(
    val onTextChange: (String) -> Unit = {},
    val onSubmit: () -> Unit = {},
    val onClear: () -> Unit = {},
    val onScopeChange: (TurnSearchScope) -> Unit = {},
)

@Composable
private fun TurnSearch(
    state: TurnsUiState,
    actions: TurnSearchActions,
) {
    OutlinedTextField(
        value = state.searchText,
        onValueChange = actions.onTextChange,
        placeholder = { Text("Search turns") },
        leadingIcon = { Icon(Icons.Outlined.Search, contentDescription = null) },
        trailingIcon = {
            if (state.searchText.isNotEmpty() || state.search.isNotEmpty()) {
                IconButton(onClick = actions.onClear, modifier = Modifier.testTag("turns_search_clear")) {
                    Icon(Icons.Outlined.Close, contentDescription = "Clear search")
                }
            }
        },
        singleLine = true,
        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
        keyboardActions = KeyboardActions(onSearch = { actions.onSubmit() }),
        modifier =
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 4.dp)
                .testTag("turns_search"),
    )
    if (state.search.isNotEmpty()) {
        Row(
            modifier = Modifier.padding(horizontal = 16.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            TurnSearchScope.entries.forEach { scope ->
                FilterChip(
                    selected = state.scope == scope,
                    onClick = { actions.onScopeChange(scope) },
                    label = { Text(scope.label) },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("turns_scope_${scope.name}"),
                )
            }
        }
    }
}

/** What was said to Biflok and what it answered, newest first. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TurnsScreen(
    state: TurnsUiState,
    onRefresh: () -> Unit,
    onFilterChange: (TurnFilter) -> Unit,
    onLoadMore: () -> Unit,
    onOpen: (Long) -> Unit,
    search: TurnSearchActions,
    modifier: Modifier = Modifier,
) {
    Column(modifier = modifier.fillMaxSize().testTag("turns_screen")) {
        Text(
            text = "Recent turns",
            style = MaterialTheme.typography.headlineMedium,
            modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 16.dp),
        )
        TurnSearch(state = state, actions = search)
        Row(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            TurnFilter.entries.forEach { filter ->
                FilterChip(
                    selected = state.filter == filter,
                    onClick = { onFilterChange(filter) },
                    label = { Text(filter.label) },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("turns_filter_${filter.name}"),
                )
            }
        }
        PullToRefreshBox(
            isRefreshing = state.loading && state.turns.isNotEmpty(),
            onRefresh = onRefresh,
            modifier = Modifier.weight(1f).fillMaxWidth(),
        ) {
            if (state.loading && state.turns.isEmpty()) {
                LoadingList(modifier = Modifier.testTag("turns_loading"), rows = 5)
            } else {
                TurnList(state = state, onRefresh = onRefresh, onLoadMore = onLoadMore, onOpen = onOpen)
            }
        }
    }
}

@Composable
private fun TurnList(
    state: TurnsUiState,
    onRefresh: () -> Unit,
    onLoadMore: () -> Unit,
    onOpen: (Long) -> Unit,
) {
    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        if (state.error != null) {
            item(key = "error") {
                ErrorState(
                    message = state.error,
                    onRetry = onRefresh,
                    modifier = Modifier.testTag("turns_error"),
                )
            }
        } else if (state.turns.isEmpty()) {
            item(key = "empty") {
                EmptyState(
                    title = "No turns",
                    message =
                        when {
                            state.search.isNotEmpty() -> "No turn here has “${state.search}” in it."
                            state.filter == TurnFilter.Marked -> "Open a turn to mark it for follow-up."
                            else -> "Nothing has been said to Biflok here yet."
                        },
                    modifier = Modifier.testTag("turns_empty"),
                )
            }
        }
        items(state.turns, key = { it.id }) { turn -> TurnCard(turn = turn, onOpen = { onOpen(turn.id) }) }
        if (state.hasMore) {
            item(key = "more") {
                OutlinedButton(
                    onClick = onLoadMore,
                    enabled = !state.loadingMore,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("turns_more"),
                ) {
                    Text(if (state.loadingMore) "Loading…" else "Show older turns")
                }
            }
        }
    }
}

/** Long messages are cut short; the turn's own page has all of it. */
@Composable
private fun TurnCard(
    turn: TurnDto,
    onOpen: () -> Unit,
) {
    val input = turn.input?.trim().orEmpty()
    val output = turn.output?.trim().orEmpty()
    val facts = turnFacts(turn)
    Card(
        modifier =
            Modifier
                .fillMaxWidth()
                .clickable(onClickLabel = "Open turn", onClick = onOpen)
                .testTag("turn_${turn.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp).padding(bottom = 12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = turnSourceLabel(turn.source),
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f),
                )
                if (turn.followup != null) StatePill(label = "Marked", tone = StatePillTone.Waiting)
                turnStatus(turn)?.let { status -> StatePill(label = status.label, tone = status.tone) }
                RelativeTime(timestamp = turn.createdAt)
            }
            Text(
                text = input.ifEmpty { "No message saved for this turn." },
                style = MaterialTheme.typography.bodyLarge,
                fontWeight = if (input.isEmpty()) FontWeight.Normal else FontWeight.SemiBold,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            if (output.isNotEmpty()) {
                Text(
                    text = output,
                    style = MaterialTheme.typography.bodyMedium,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            turn.followup?.comment?.takeIf { it.isNotBlank() }?.let { comment ->
                Text(
                    text = "Follow-up: $comment",
                    style = MaterialTheme.typography.bodySmall,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (facts.isNotEmpty()) {
                Text(
                    text = facts,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun TurnsScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        TurnsScreen(
            state =
                TurnsUiState(
                    loading = false,
                    turns =
                        listOf(
                            TurnDto(
                                id = 2,
                                createdAt = "2026-12-17T18:05:00Z",
                                source = "desktop",
                                outcome = "step_cap",
                                durationMs = 53828.0,
                                input = "Close the browser",
                            ),
                            TurnDto(
                                id = 1,
                                createdAt = "2026-12-17T17:56:00Z",
                                source = "stream",
                                outcome = "ok",
                                durationMs = 2400.0,
                                input = "Turn off the office light",
                                output = "The office light is off.",
                                origin = TurnOrigin(area = "office", person = "hugo"),
                            ),
                        ),
                    hasMore = true,
                ),
            onRefresh = {},
            onFilterChange = {},
            onLoadMore = {},
            onOpen = {},
            search = TurnSearchActions(),
        )
    }
}
