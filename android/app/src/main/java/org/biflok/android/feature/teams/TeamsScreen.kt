package org.biflok.android.feature.teams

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
import org.biflok.android.core.ui.theme.BiflokTheme

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TeamsScreen(
    state: TeamsUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onOpenTeam: (String) -> Unit,
    modifier: Modifier = Modifier,
    serverOrigin: String? = null,
) {
    when {
        state.loading && state.teams.isEmpty() -> {
            LoadingList(
                modifier = modifier.fillMaxSize().testTag("teams_loading"),
                rows = 4,
            )
        }
        state.error != null && state.teams.isEmpty() -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.fillMaxSize().testTag("teams_error"),
                title = "Could not load teams",
            )
        }
        else -> {
            PullToRefreshBox(
                isRefreshing = state.refreshing,
                onRefresh = onRefresh,
                modifier = modifier.fillMaxSize().testTag("teams_screen"),
            ) {
                LazyColumn(
                    modifier = Modifier.fillMaxSize().testTag("teams_list"),
                    contentPadding = PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    item(key = "header") {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(
                                text = "Teams",
                                style = MaterialTheme.typography.headlineMedium,
                                fontWeight = FontWeight.SemiBold,
                            )
                            Text(
                                text = "Agents that argue a question out before you decide. Teams advise; they never change anything.",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    if (state.error != null) {
                        item(key = "error") {
                            Row(
                                modifier = Modifier.fillMaxWidth().testTag("teams_inline_error"),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    text = state.error,
                                    color = MaterialTheme.colorScheme.error,
                                    style = MaterialTheme.typography.bodyMedium,
                                    modifier = Modifier.weight(1f),
                                )
                                TextButton(onClick = onRetry) { Text("Retry") }
                            }
                        }
                    }
                    if (state.teams.isEmpty()) {
                        item(key = "empty") {
                            EmptyState(
                                title = "No teams yet",
                                message = "No teams have been set up yet.",
                                actionLabel = "Refresh",
                                onAction = onRefresh,
                            )
                        }
                    } else {
                        items(state.teams, key = { it.id }) { team ->
                            TeamCard(
                                team = team,
                                serverOrigin = serverOrigin,
                                onClick = { onOpenTeam(team.id) },
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun TeamCard(
    team: TeamDto,
    serverOrigin: String?,
    onClick: () -> Unit,
) {
    Card(
        onClick = onClick,
        modifier = Modifier.fillMaxWidth().testTag("team_card_${team.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Row(
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    team.members.take(5).forEach { member ->
                        BeeAvatar(
                            name = member.displayName,
                            avatarUrl = member.avatar,
                            accent = null,
                            serverOrigin = serverOrigin,
                            size = 30.dp,
                        )
                    }
                }
                Text(
                    text = team.displayName,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.padding(start = 12.dp).weight(1f),
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Text(
                text =
                    "${team.displayProtocol} · ${team.members.size} members · " +
                        "${team.rounds} round${if (team.rounds == 1) "" else "s"}",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (team.description.isNotBlank()) {
                Text(
                    text = team.description,
                    style = MaterialTheme.typography.bodyMedium,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun TeamsScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        TeamsScreen(
            state =
                TeamsUiState(
                    loading = false,
                    teams =
                        listOf(
                            TeamDto(
                                id = "research-debate",
                                name = "Research debate",
                                description = "Researcher argues both readings of the evidence.",
                                protocol = "debate",
                                members =
                                    listOf(
                                        TeamMemberDto(beeId = "scout", role = "side_a", name = "Scout"),
                                        TeamMemberDto(beeId = "verifier", role = "judge", name = "Verifier"),
                                    ),
                                rounds = 2,
                                seeded = true,
                            ),
                        ),
                ),
            onRefresh = {},
            onRetry = {},
            onOpenTeam = {},
        )
    }
}
