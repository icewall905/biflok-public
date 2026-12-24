package org.biflok.android.feature.teams

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.theme.BiflokTheme

@Composable
fun TeamDetailScreen(
    state: TeamDetailUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onRetryAction: () -> Unit,
    onStartTeam: (String) -> Unit,
    modifier: Modifier = Modifier,
    onDismissActionError: () -> Unit = {},
    serverOrigin: String? = null,
) {
    var showAskSheet by remember { mutableStateOf(false) }
    var confirmStart by remember { mutableStateOf(false) }
    var question by remember { mutableStateOf("") }

    val team = state.team
    Box(modifier = modifier.fillMaxSize()) {
        when {
            state.loading && team == null -> {
                LoadingList(
                    modifier = Modifier.fillMaxSize().testTag("team_detail_loading"),
                    rows = 4,
                )
            }
            state.error != null && team == null -> {
                ErrorState(
                    message = state.error,
                    onRetry = onRetry,
                    modifier = Modifier.fillMaxSize().testTag("team_detail_error"),
                    title = "Could not load the team",
                )
            }
            team == null -> {
                ErrorState(
                    message = "Team not found.",
                    onRetry = onRetry,
                    modifier = Modifier.fillMaxSize().testTag("team_detail_missing"),
                )
            }
            else -> {
                Column(
                    modifier =
                        Modifier
                            .fillMaxSize()
                            .verticalScroll(rememberScrollState())
                            .padding(16.dp)
                            .testTag("team_detail_screen"),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Text(
                                text = team.displayName,
                                style = MaterialTheme.typography.headlineMedium,
                                fontWeight = FontWeight.SemiBold,
                                modifier = Modifier.weight(1f),
                            )
                        }
                        Text(
                            text =
                                "${team.displayProtocol} · ${team.rounds} round${if (team.rounds == 1) "" else "s"} · " +
                                    "${team.members.size} members",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.primary,
                        )
                        if (team.description.isNotBlank()) {
                            Text(
                                text = team.description,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }

                    if (state.error != null) {
                        Row(
                            modifier = Modifier.fillMaxWidth().testTag("team_detail_inline_error"),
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

                    Button(
                        onClick = {
                            onDismissActionError()
                            showAskSheet = true
                        },
                        enabled = !state.starting,
                        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("team_ask_button"),
                    ) {
                        Text(if (state.starting) "Starting…" else "Ask the team")
                    }

                    if (state.actionError != null) {
                        Column(
                            modifier = Modifier.fillMaxWidth().testTag("team_action_error"),
                            verticalArrangement = Arrangement.spacedBy(2.dp),
                        ) {
                            Text(
                                text = state.actionError,
                                color = MaterialTheme.colorScheme.error,
                                style = MaterialTheme.typography.bodyMedium,
                            )
                            TextButton(onClick = onRetryAction) { Text("Retry") }
                        }
                    }

                    Text(
                        text = "Members",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    team.members.forEachIndexed { index, member ->
                        Card(
                            modifier = Modifier.fillMaxWidth().testTag("team_member_$index"),
                        ) {
                            Row(
                                modifier = Modifier.fillMaxWidth().padding(12.dp),
                                verticalAlignment = Alignment.Top,
                                horizontalArrangement = Arrangement.spacedBy(12.dp),
                            ) {
                                BeeAvatar(
                                    name = member.displayName,
                                    avatarUrl = member.avatar,
                                    accent = null,
                                    serverOrigin = serverOrigin,
                                    size = 40.dp,
                                )
                                Column(
                                    modifier = Modifier.weight(1f),
                                    verticalArrangement = Arrangement.spacedBy(2.dp),
                                ) {
                                    Text(
                                        text = "${member.displayName} · ${member.displayRole}",
                                        style = MaterialTheme.typography.titleSmall,
                                    )
                                    val stance = member.displayStance
                                    if (stance != null) {
                                        Text(
                                            text = "“$stance”",
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                    }
                                }
                            }
                        }
                    }

                    Text(
                        text = "History",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    val historyError = state.historyError
                    when {
                        historyError != null -> {
                            Column(
                                modifier = Modifier.fillMaxWidth().testTag("team_history_error"),
                            ) {
                                Text(
                                    text = historyError,
                                    color = MaterialTheme.colorScheme.error,
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                                TextButton(onClick = onRetry) { Text("Retry") }
                            }
                        }
                        state.history.isEmpty() -> {
                            Text(
                                text = "No history yet.",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.testTag("team_history_empty"),
                            )
                        }
                        else -> {
                            state.history.forEach { revision ->
                                Card(
                                    modifier = Modifier.fillMaxWidth().testTag("team_revision_${revision.rev}"),
                                ) {
                                    Column(
                                        modifier = Modifier.fillMaxWidth().padding(12.dp),
                                        verticalArrangement = Arrangement.spacedBy(2.dp),
                                    ) {
                                        Row(
                                            modifier = Modifier.fillMaxWidth(),
                                            verticalAlignment = Alignment.CenterVertically,
                                        ) {
                                            Text(
                                                text = "Rev ${revision.rev} · ${revision.displayOp}",
                                                style = MaterialTheme.typography.titleSmall,
                                                modifier = Modifier.weight(1f),
                                            )
                                            val createdAt = revision.createdAt
                                            if (!createdAt.isNullOrBlank()) {
                                                RelativeTime(timestamp = createdAt)
                                            }
                                        }
                                        val via = revision.via?.takeIf { it.isNotBlank() }
                                        val authorLine =
                                            if (via != null) {
                                                "By ${revision.displayAuthor} · $via"
                                            } else {
                                                "By ${revision.displayAuthor}"
                                            }
                                        Text(
                                            text = authorLine,
                                            style = MaterialTheme.typography.labelMedium,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                        val reason = revision.reason?.trim()
                                        if (!reason.isNullOrEmpty()) {
                                            Text(
                                                text = reason,
                                                style = MaterialTheme.typography.bodySmall,
                                            )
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

    if (showAskSheet) {
        AskTeamSheet(
            protocol = team?.protocol ?: "debate",
            question = question,
            starting = state.starting,
            onQuestionChange = { question = it },
            onDismiss = { showAskSheet = false },
            onRequestStart = {
                if (!state.starting) {
                    confirmStart = true
                }
            },
        )
    }

    if (confirmStart) {
        ConfirmDialog(
            title = "Start this team run?",
            message = "The team will work on:\n\n${question.trim()}",
            confirmLabel = "Start team run",
            dismissLabel = "Not yet",
            tone = ConfirmTone.Outward,
            onConfirm = {
                confirmStart = false
                showAskSheet = false
                val cleaned = question.trim()
                question = ""
                onStartTeam(cleaned)
            },
            onDismiss = { confirmStart = false },
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AskTeamSheet(
    protocol: String,
    question: String,
    starting: Boolean,
    onQuestionChange: (String) -> Unit,
    onDismiss: () -> Unit,
    onRequestStart: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
    ) {
        Column(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp)
                    .padding(bottom = 24.dp)
                    .testTag("team_ask_sheet"),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(text = "Ask the team", style = MaterialTheme.typography.titleLarge)
            OutlinedTextField(
                value = question,
                onValueChange = { onQuestionChange(it.take(MAX_TEAM_QUESTION)) },
                label = { Text("Question") },
                enabled = !starting,
                minLines = 3,
                maxLines = 6,
                supportingText = {
                    Text(
                        protocolDescription(protocol).ifBlank {
                            "You get the team's answer, with any disagreement spelled out."
                        },
                    )
                },
                modifier = Modifier.fillMaxWidth().testTag("team_question_input"),
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedButton(
                    onClick = onDismiss,
                    enabled = !starting,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("team_ask_cancel"),
                ) {
                    Text("Cancel")
                }
                Button(
                    onClick = onRequestStart,
                    enabled = question.isNotBlank() && !starting,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("team_ask_start"),
                ) {
                    Text(if (starting) "Starting…" else "Start run")
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun TeamDetailScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        TeamDetailScreen(
            state =
                TeamDetailUiState(
                    loading = false,
                    team =
                        TeamDto(
                            id = "research-debate",
                            name = "Research debate",
                            description = "Researcher argues both readings of the evidence.",
                            protocol = "debate",
                            members =
                                listOf(
                                    TeamMemberDto(
                                        beeId = "scout",
                                        role = "side_a",
                                        stance = "Argue for the strongest reading",
                                        name = "Scout",
                                    ),
                                    TeamMemberDto(beeId = "verifier", role = "judge", name = "Verifier"),
                                ),
                        ),
                    history =
                        listOf(
                            TeamRevisionDto(rev = 1, op = "seed", authorKind = "system", reason = "Seeded built-in bee"),
                        ),
                ),
            onRefresh = {},
            onRetry = {},
            onRetryAction = {},
            onStartTeam = {},
        )
    }
}
