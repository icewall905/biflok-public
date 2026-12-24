package org.biflok.android.feature.teams

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import org.biflok.android.core.ui.MarkdownText
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.theme.BiflokTheme

@Composable
fun TeamRunScreen(
    state: TeamRunUiState,
    onRetry: () -> Unit,
    onRetryAction: () -> Unit,
    onCancelRun: () -> Unit,
    modifier: Modifier = Modifier,
    serverOrigin: String? = null,
) {
    var confirmCancel by remember { mutableStateOf(false) }
    val run = state.run

    when {
        state.loading && run == null -> {
            LoadingList(
                modifier = modifier.fillMaxSize().testTag("team_run_loading"),
                rows = 4,
            )
            return
        }
        state.error != null && run == null -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.fillMaxSize().testTag("team_run_error"),
                title = "Could not load the team run",
            )
            return
        }
        run == null -> {
            ErrorState(
                message = "Run not found.",
                onRetry = onRetry,
                modifier = modifier.fillMaxSize().testTag("team_run_missing"),
            )
            return
        }
    }

    val team = state.team
    val visiblePosts = state.posts.filterNot { it.hidden }
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp)
                .testTag("team_run_screen"),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            if (team != null) {
                Text(
                    text = "${team.displayName} · ${team.displayProtocol}",
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.primary,
                )
            }
            Text(
                text = run.question.ifBlank { "Team run" },
                style = MaterialTheme.typography.headlineSmall,
                fontWeight = FontWeight.SemiBold,
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                StatePill(
                    label = teamRunStatusLabel(run, team),
                    tone = runStatusTone(run.status),
                )
                val createdAt = run.createdAt
                if (!createdAt.isNullOrBlank()) {
                    RelativeTime(timestamp = createdAt)
                }
            }
            val stats = run.statSummary
            if (!stats.isNullOrBlank()) {
                Text(
                    text = stats,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }

        if (state.actionError != null) {
            Column(
                modifier = Modifier.fillMaxWidth().testTag("team_run_action_error"),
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

        if (run.isLive) {
            OutlinedButton(
                onClick = { confirmCancel = true },
                enabled = !state.cancelling,
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("team_cancel_run"),
            ) {
                Text(if (state.cancelling) "Cancelling…" else "Cancel run")
            }
        }

        val answer = run.displayAnswer
        if (answer != null) {
            Card(
                modifier = Modifier.fillMaxWidth().testTag("team_answer_card"),
            ) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(14.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text(
                        text = "The team's answer",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    MarkdownText(markdown = answer)
                }
            }
        }

        val dissent = run.displayDissent
        if (dissent != null) {
            Card(
                modifier = Modifier.fillMaxWidth().testTag("team_dissent_card"),
            ) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(14.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text(
                        text = "Dissent",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.tertiary,
                    )
                    MarkdownText(markdown = dissent)
                }
            }
        }

        Text(
            text = "How they got there",
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
        )
        if (state.transcriptError != null) {
            Column(
                modifier = Modifier.fillMaxWidth().testTag("team_transcript_error"),
            ) {
                Text(
                    text = state.transcriptError,
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                )
                TextButton(onClick = onRetry) { Text("Retry") }
            }
        }
        if (visiblePosts.isEmpty()) {
            Text(
                text = if (run.isLive) "The first posts appear here in a moment." else "No transcript yet.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.testTag("team_transcript_empty"),
            )
        } else {
            visiblePosts.forEach { post ->
                TeamPostCard(
                    post = post,
                    team = team,
                    serverOrigin = serverOrigin,
                )
            }
        }
    }

    if (confirmCancel) {
        ConfirmDialog(
            title = "Cancel this team run?",
            message = "The team stops early; its answer may be incomplete.",
            confirmLabel = "Cancel team run",
            dismissLabel = "Keep running",
            tone = ConfirmTone.Destructive,
            onConfirm = {
                confirmCancel = false
                onCancelRun()
            },
            onDismiss = { confirmCancel = false },
        )
    }
}

@Composable
private fun TeamPostCard(
    post: TeamPostDto,
    team: TeamDto?,
    serverOrigin: String?,
) {
    val member = team?.members?.firstOrNull { it.beeId == post.author.ref }
    val authorName =
        post.author.name
            ?.trim()
            ?.takeIf { it.isNotEmpty() }
    val name = authorName ?: member?.displayName ?: post.author.ref.ifBlank { "Team member" }
    val postRole =
        post.author.role
            ?.trim()
            ?.takeIf { it.isNotEmpty() }
    val role = member?.let { roleLabel(it.role) } ?: postRole
    Card(
        modifier = Modifier.fillMaxWidth().testTag("team_post_${post.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                BeeAvatar(
                    name = name,
                    avatarUrl = post.author.avatar ?: member?.avatar,
                    accent = null,
                    serverOrigin = serverOrigin,
                    size = 32.dp,
                )
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = name,
                        style = MaterialTheme.typography.titleSmall,
                    )
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        if (role != null) {
                            Text(
                                text = role,
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.primary,
                            )
                        }
                        val createdAt = post.createdAt
                        if (!createdAt.isNullOrBlank()) {
                            RelativeTime(timestamp = createdAt)
                        }
                    }
                }
            }
            MarkdownText(markdown = post.body)
        }
    }
}

private fun runStatusTone(status: String): StatePillTone =
    when (status) {
        "queued" -> StatePillTone.Waiting
        "running" -> StatePillTone.Working
        "done" -> StatePillTone.Info
        "partial" -> StatePillTone.Waiting
        "failed" -> StatePillTone.Failed
        "cancelled" -> StatePillTone.Neutral
        else -> StatePillTone.Neutral
    }

@Preview(showBackground = true)
@Composable
private fun TeamRunScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        TeamRunScreen(
            state =
                TeamRunUiState(
                    runId = 77L,
                    loading = false,
                    run =
                        TeamRunDto(
                            id = 77L,
                            teamId = "research-debate",
                            question = "Should we replace the dishwasher now or wait until spring?",
                            status = "done",
                            round = 2,
                            answer = "**Replace it now.** Repair costs are rising.",
                            dissent = "Verifier notes that waiting could find a sale.",
                            createdAt = "2026-12-16T17:00:00Z",
                        ),
                    team =
                        TeamDto(
                            id = "research-debate",
                            name = "Research debate",
                            protocol = "debate",
                            rounds = 2,
                            members =
                                listOf(
                                    TeamMemberDto(beeId = "scout", role = "side_a", name = "Scout"),
                                    TeamMemberDto(beeId = "verifier", role = "judge", name = "Verifier"),
                                ),
                        ),
                    posts =
                        listOf(
                            TeamPostDto(
                                id = 501L,
                                author =
                                    TeamPostAuthorDto(
                                        kind = "bee",
                                        ref = "scout",
                                        name = "Scout",
                                        avatar = "/avatars/scout.png",
                                    ),
                                body = "Side A: replacing now avoids **another repair**.",
                                createdAt = "2026-12-16T17:00:20Z",
                            ),
                        ),
                ),
            onRetry = {},
            onRetryAction = {},
            onCancelRun = {},
        )
    }
}
