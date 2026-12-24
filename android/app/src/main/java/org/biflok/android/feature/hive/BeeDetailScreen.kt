package org.biflok.android.feature.hive

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.theme.BiflokTheme

@Composable
fun BeeDetailScreen(
    state: BeeDetailUiState,
    onTabSelected: (BeeTab) -> Unit,
    onRetry: () -> Unit,
    onRetryTab: (BeeTab) -> Unit,
    onLoadMoreRuns: () -> Unit,
    onOpenRun: (Long) -> Unit,
    onEditInConsole: () -> Unit,
    modifier: Modifier = Modifier,
    serverOrigin: String? = null,
) {
    val bee = state.bee
    when {
        state.loading && bee == null -> {
            LoadingList(modifier = modifier.testTag("bee_detail_loading"), rows = 4)
            return
        }
        state.error != null && bee == null -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.testTag("bee_detail_error"),
            )
            return
        }
        bee == null -> {
            EmptyState(
                title = "Bee not found",
                message = "It may have been removed.",
                modifier = modifier,
            )
            return
        }
    }

    Column(
        modifier = modifier.fillMaxSize().testTag("bee_detail_screen"),
    ) {
        BeeHeader(
            bee = bee,
            mood = state.life?.mood,
            serverOrigin = serverOrigin,
        )
        TabRow(selectedTabIndex = state.selectedTab.ordinal) {
            BeeTab.entries.forEach { tab ->
                Tab(
                    selected = state.selectedTab == tab,
                    onClick = { onTabSelected(tab) },
                    text = { Text(tab.label) },
                    modifier = Modifier.testTag("bee_tab_${tab.name.lowercase()}"),
                )
            }
        }
        Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
            when (state.selectedTab) {
                BeeTab.Runs -> {
                    BeeRunsTab(
                        state = state,
                        onOpenRun = onOpenRun,
                        onLoadMoreRuns = onLoadMoreRuns,
                        onRetry = { onRetryTab(BeeTab.Runs) },
                    )
                }
                BeeTab.Journal -> {
                    BeeJournalTab(
                        state = state,
                        onRetry = { onRetryTab(BeeTab.Journal) },
                    )
                }
                BeeTab.Automations -> {
                    BeeAutomationsTab(
                        state = state,
                        onRetry = { onRetryTab(BeeTab.Automations) },
                    )
                }
                BeeTab.About -> {
                    BeeAboutTab(
                        bee = bee,
                        state = state,
                        onEditInConsole = onEditInConsole,
                        onRetryHistory = { onRetryTab(BeeTab.About) },
                    )
                }
            }
        }
    }
}

@Composable
private fun BeeHeader(
    bee: Bee,
    mood: String?,
    serverOrigin: String?,
) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(16.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.Top,
    ) {
        BeeAvatar(
            name = bee.name,
            avatarUrl = beePortrait(bee.id, bee.avatar),
            accent = bee.accent,
            serverOrigin = serverOrigin,
            size = 64.dp,
        )
        Column(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = bee.name,
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                if (!bee.enabled) {
                    StatePill(label = "Off", tone = org.biflok.android.core.ui.StatePillTone.Neutral)
                }
            }
            val subtitle =
                listOf(
                    roleName(bee.role),
                    bee.colonyRole?.let { "Colony $it" }.orEmpty(),
                ).filter { it.isNotEmpty() }.joinToString(" · ")
            if (subtitle.isNotEmpty()) {
                Text(
                    text = subtitle,
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.primary,
                )
            }
            val tagline = bee.tagline?.trim().orEmpty()
            if (tagline.isNotEmpty()) {
                Text(
                    text = tagline,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            val moodText = mood?.trim()?.takeIf { it.isNotEmpty() }
            if (moodText != null) {
                Text(
                    text = "Mood: $moodText",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.testTag("bee_mood"),
                )
            }
        }
    }
}

@Composable
private fun BeeRunsTab(
    state: BeeDetailUiState,
    onOpenRun: (Long) -> Unit,
    onLoadMoreRuns: () -> Unit,
    onRetry: () -> Unit,
) {
    when {
        state.runsLoading && state.runs.isEmpty() -> LoadingList(rows = 3)
        state.runsError != null && state.runs.isEmpty() -> ErrorState(message = state.runsError, onRetry = onRetry)
        state.runs.isEmpty() -> {
            EmptyState(
                title = "No runs yet",
                message = "This bee hasn't run anything yet.",
            )
        }
        else -> {
            LazyColumn(
                modifier = Modifier.fillMaxSize().testTag("bee_runs_tab"),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (state.runsError != null) {
                    item(key = "runs_error") {
                        Text(
                            text = state.runsError,
                            color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                        )
                    }
                }
                items(state.runs, key = { it.id }) { run ->
                    BeeRunRow(run = run, onClick = { onOpenRun(run.id) })
                }
                if (state.runsMore) {
                    item(key = "older") {
                        TextButton(
                            onClick = onLoadMoreRuns,
                            enabled = !state.runsLoadingMore,
                            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp).testTag("older_runs"),
                        ) {
                            Text(if (state.runsLoadingMore) "Loading…" else "Older runs")
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun BeeRunRow(
    run: BeeRun,
    onClick: () -> Unit,
) {
    val outcome = runOutcomeDisplay(run.outcome)
    Card(
        modifier =
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp)
                .clickable(onClick = onClick)
                .testTag("bee_run_${run.id}"),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = run.automationTitle.ifBlank { "Run ${run.id}" },
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                StatePill(label = outcome.label, tone = outcome.tone)
            }
            val description = run.summary?.takeIf { it.isNotBlank() } ?: run.error?.takeIf { it.isNotBlank() }
            Text(
                text = description ?: "No summary",
                style = MaterialTheme.typography.bodyMedium,
                maxLines = 3,
                overflow = TextOverflow.Ellipsis,
            )
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RelativeTime(timestamp = run.startedAt)
                val duration = durationLabel(run.durationMs)
                if (duration.isNotEmpty()) {
                    Text(
                        text = duration,
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

@Composable
private fun BeeJournalTab(
    state: BeeDetailUiState,
    onRetry: () -> Unit,
) {
    when {
        state.lifeLoading && state.life == null -> LoadingList(rows = 3)
        state.lifeError != null && state.life == null -> ErrorState(message = state.lifeError, onRetry = onRetry)
        else -> {
            val life = state.life
            Column(
                modifier =
                    Modifier
                        .fillMaxSize()
                        .verticalScroll(rememberScrollState())
                        .padding(16.dp)
                        .testTag("bee_journal_tab"),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                if (state.lifeError != null) {
                    Text(
                        text = state.lifeError,
                        color = MaterialTheme.colorScheme.error,
                    )
                }
                if (life == null) {
                    EmptyState(
                        title = "No journal yet",
                        message = "This bee hasn't recorded anything.",
                    )
                } else {
                    val mood = life.mood?.trim().orEmpty()
                    if (mood.isNotEmpty()) {
                        Text("Mood", style = MaterialTheme.typography.titleSmall)
                        Text(mood, style = MaterialTheme.typography.bodyLarge)
                    }
                    if (life.interests.isNotEmpty()) {
                        Text("Interests", style = MaterialTheme.typography.titleSmall)
                        Text(life.interests.joinToString(", "), style = MaterialTheme.typography.bodyLarge)
                    }
                    if (life.story.isNotBlank()) {
                        Text("Story so far", style = MaterialTheme.typography.titleSmall)
                        Text(life.story, style = MaterialTheme.typography.bodyLarge)
                    }
                    if (life.threads.isNotEmpty()) {
                        Text("On its mind", style = MaterialTheme.typography.titleSmall)
                        life.threads.forEach { thread ->
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text("• ${thread.text}", style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
                                if (thread.since != null) {
                                    RelativeTime(timestamp = thread.since)
                                }
                            }
                        }
                    }
                    Text("Journal", style = MaterialTheme.typography.titleMedium)
                    if (life.journal.isEmpty()) {
                        Text(
                            text = "No journal notes yet.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    } else {
                        life.journal.forEach { entry ->
                            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Text(
                                        text = entry.kind,
                                        style = MaterialTheme.typography.labelMedium,
                                        color = MaterialTheme.colorScheme.primary,
                                    )
                                    RelativeTime(timestamp = entry.createdAt)
                                }
                                Text(entry.text, style = MaterialTheme.typography.bodyMedium)
                                HorizontalDivider()
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun BeeAutomationsTab(
    state: BeeDetailUiState,
    onRetry: () -> Unit,
) {
    when {
        state.automationsLoading && state.automations.isEmpty() -> LoadingList(rows = 3)
        state.automationsError != null && state.automations.isEmpty() -> ErrorState(message = state.automationsError, onRetry = onRetry)
        state.automations.isEmpty() -> {
            EmptyState(
                title = "No automations yet",
                message = "This bee has nothing scheduled.",
            )
        }
        else -> {
            LazyColumn(
                modifier = Modifier.fillMaxSize().testTag("bee_automations_tab"),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(state.automations, key = { it.id }) { automation ->
                    val status = automationStatusDisplay(automation.status)
                    Card(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                    ) {
                        Column(
                            modifier = Modifier.fillMaxWidth().padding(12.dp),
                            verticalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Text(
                                    text = automation.title,
                                    style = MaterialTheme.typography.titleMedium,
                                    fontWeight = FontWeight.Medium,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                StatePill(label = status.label, tone = status.tone)
                            }
                            Text(
                                text = triggerWords(automation.trigger),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            if (automation.lastOutcome != null) {
                                val outcome = runOutcomeDisplay(automation.lastOutcome)
                                Text(
                                    text = "Last run: ${outcome.label}",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            if (automation.nextRunAt != null) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text(
                                        text = "Next run ",
                                        style = MaterialTheme.typography.labelMedium,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                    RelativeTime(timestamp = automation.nextRunAt)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun BeeAboutTab(
    bee: Bee,
    state: BeeDetailUiState,
    onEditInConsole: () -> Unit,
    onRetryHistory: () -> Unit,
) {
    Column(
        modifier =
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp)
                .testTag("bee_about_tab"),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("About", style = MaterialTheme.typography.titleMedium)
        if (bee.description.isNotBlank()) {
            Text(bee.description, style = MaterialTheme.typography.bodyLarge)
        }
        Text("Instruction", style = MaterialTheme.typography.titleSmall)
        Text(
            text = bee.prompt.ifBlank { "No instruction set." },
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.testTag("bee_instruction"),
        )
        if (bee.skills.isNotEmpty()) {
            Text("Skills", style = MaterialTheme.typography.titleSmall)
            Text(bee.skills.joinToString(", "), style = MaterialTheme.typography.bodyMedium)
        }
        Text("Tools", style = MaterialTheme.typography.titleSmall)
        if (bee.tools.isEmpty()) {
            Text(
                text = "No tools",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.testTag("bee_tools"),
            )
        } else {
            Column(modifier = Modifier.testTag("bee_tools"), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                bee.tools.forEach { tool ->
                    Text("• $tool", style = MaterialTheme.typography.bodyMedium)
                }
            }
        }
        Row(
            horizontalArrangement = Arrangement.spacedBy(12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "Model: ${bee.modelRole}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                text = "Revision: ${bee.rev}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Button(
            onClick = onEditInConsole,
            modifier = Modifier.heightIn(min = 48.dp).testTag("bee_edit_console"),
        ) {
            Text("Edit in console")
        }
        HorizontalDivider()
        Text("History", style = MaterialTheme.typography.titleSmall)
        when {
            state.historyLoading && state.history.isEmpty() -> Text("Loading history…")
            state.historyError != null && state.history.isEmpty() -> {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(state.historyError, color = MaterialTheme.colorScheme.error)
                    TextButton(onClick = onRetryHistory) { Text("Retry") }
                }
            }
            state.history.isEmpty() -> {
                Text(
                    text = "No revisions recorded.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            else -> {
                state.history.forEach { revision ->
                    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Text(
                                text = "Rev ${revision.rev}",
                                style = MaterialTheme.typography.labelLarge,
                                fontWeight = FontWeight.Medium,
                            )
                            Text(
                                text = revision.op,
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            if (revision.createdAt.isNotBlank()) {
                                RelativeTime(timestamp = revision.createdAt)
                            }
                        }
                        if (!revision.reason.isNullOrBlank()) {
                            Text(revision.reason, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun BeeDetailScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        BeeDetailScreen(
            state =
                BeeDetailUiState(
                    beeId = "scout",
                    loading = false,
                    bee =
                        Bee(
                            id = "scout",
                            name = "Scout",
                            role = "scout",
                            prompt = "Watch releases and report changes.",
                            toolGrants = listOf("web.*", "board.read"),
                        ),
                    life = BeeLife(mood = "curious"),
                    runs =
                        listOf(
                            BeeRun(
                                id = 501,
                                automationTitle = "Release watch",
                                outcome = "success",
                                summary = "Found a new release.",
                                startedAt = "2026-12-16T17:05:00Z",
                            ),
                        ),
                    runsLoaded = true,
                ),
            onTabSelected = {},
            onRetry = {},
            onRetryTab = {},
            onLoadMoreRuns = {},
            onOpenRun = {},
            onEditInConsole = {},
        )
    }
}
