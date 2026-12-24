package org.biflok.android.feature.mailtriage

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.Eyebrow
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MailTriageOverviewScreen(
    state: MailTriageOverviewUiState,
    onSelectRange: (String) -> Unit,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onOpenActivity: () -> Unit,
    modifier: Modifier = Modifier,
    onOpenItem: (Long) -> Unit = {},
    onOpenSettings: () -> Unit = {},
    onSelectTab: (MailTab) -> Unit = {},
) {
    PullToRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = onRefresh,
        modifier = modifier.fillMaxSize().testTag("mailtriage_overview_screen"),
    ) {
        when {
            state.loading && state.overview == null -> {
                LoadingList(
                    modifier = Modifier.testTag("mailtriage_overview_loading"),
                    rows = 4,
                )
            }
            state.error != null && state.overview == null -> {
                ErrorState(
                    message = state.error,
                    onRetry = onRetry,
                    modifier = Modifier.testTag("mailtriage_overview_error"),
                )
            }
            else -> {
                val overview = state.overview
                LazyColumn(
                    modifier = Modifier.fillMaxSize().testTag("mailtriage_overview"),
                    contentPadding = PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    // The Mail screen's top tabs (04 §4.6): Mailbox · Postmaster (this overview) ·
                    // Activity · Sent · Settings.
                    item(key = "tabs") {
                        MailTopTabs(selected = MailTab.Postmaster, onSelect = onSelectTab)
                    }
                    item(key = "header") {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(
                                text = "Mail",
                                style = MaterialTheme.typography.headlineMedium,
                            )
                            Text(
                                text = "What Postmaster handled for you.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Text(
                                    text = "Overview",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                                TextButton(
                                    onClick = onOpenSettings,
                                    modifier = Modifier.testTag("mailtriage_open_settings"),
                                ) {
                                    Text("Settings")
                                }
                            }
                            if (state.error != null) {
                                Row(
                                    modifier = Modifier.fillMaxWidth().testTag("mailtriage_overview_inline_error"),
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
                    item(key = "range") {
                        RangeChips(selected = state.range, onSelect = onSelectRange)
                    }
                    if (overview == null) {
                        item(key = "empty") {
                            EmptyState(
                                title = "Nothing here yet",
                                message = "Set up a mailbox in the console and Postmaster's work will show up here.",
                                modifier = Modifier.testTag("mailtriage_overview_empty"),
                            )
                        }
                    } else {
                        if (overview.profiles.isEmpty() && overview.attention.isEmpty() && overview.totals.handled == 0) {
                            item(key = "empty") {
                                EmptyState(
                                    title = "Nothing here yet",
                                    message = "Set up a mailbox in the console and Postmaster's work will show up here.",
                                    modifier = Modifier.testTag("mailtriage_overview_empty"),
                                )
                            }
                        }
                        item(key = "hero") { SummaryHero(totals = overview.totals, range = overview.range) }
                        if (overview.profiles.isNotEmpty()) {
                            item(key = "profiles_title") { SectionTitle("Mailboxes") }
                            items(overview.profiles, key = { "profile_${it.id}" }) { profile ->
                                ProfileStatusCard(profile)
                            }
                        }
                        item(key = "counters_title") { SectionTitle("In ${rangeLabel(overview.range)}") }
                        item(key = "counters") {
                            CountersCard(
                                totals = overview.totals,
                                onOpenActivity = onOpenActivity,
                            )
                        }
                        item(key = "timeline") {
                            ChartCard(title = "Over time", empty = overview.timeline.isEmpty(), emptyText = "No mail in this range.") {
                                OutcomeLegend()
                                TimelineBars(buckets = overview.timeline)
                            }
                        }
                        item(key = "categories") {
                            ChartCard(
                                title = "By category",
                                empty = overview.byCategory.isEmpty(),
                                emptyText = "No mail by category in this range.",
                            ) {
                                CategoryBars(rows = overview.byCategory)
                            }
                        }
                        item(key = "senders") {
                            ChartCard(
                                title = "Top senders",
                                empty = overview.topSenders.isEmpty(),
                                emptyText = "No senders in this range.",
                            ) {
                                SenderBars(rows = overview.topSenders)
                            }
                        }
                        item(key = "attention_title") { SectionTitle("Needs attention") }
                        if (overview.attention.isEmpty()) {
                            item(key = "attention_empty") {
                                Text(
                                    text = "Nothing needs your attention.",
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.testTag("mailtriage_attention_empty"),
                                )
                            }
                        } else {
                            items(overview.attention, key = { "attention_${it.id}" }) { item ->
                                AttentionCard(item = item, onClick = { onOpenItem(item.id) })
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
private fun RangeChips(
    selected: String,
    onSelect: (String) -> Unit,
) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        MAIL_TRIAGE_RANGES.forEach { range ->
            FilterChip(
                selected = range == selected,
                onClick = { onSelect(range) },
                label = { Text(rangeLabel(range)) },
                modifier = Modifier.testTag("mailtriage_range_$range"),
            )
        }
    }
}

@Composable
private fun SectionTitle(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.titleMedium,
        fontWeight = FontWeight.SemiBold,
        modifier = Modifier.padding(top = 6.dp),
    )
}

@Composable
private fun profileStatusColor(status: String): androidx.compose.ui.graphics.Color {
    val colors = LocalBiflokColors.current
    return when (status) {
        "active" -> colors.ok
        "paused" -> colors.warn
        "error" -> colors.bad
        "dry_run" -> colors.info
        else -> colors.faint
    }
}

@Composable
private fun ProfileStatusCard(profile: OverviewProfileDto) {
    val status = profileStatusDisplay(profile.status)
    Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_profile_${profile.id}")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                StatusDot(color = profileStatusColor(profile.status))
                Text(
                    text = profile.name.ifBlank { "Unnamed mailbox" },
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                // The status pill already says "Dry run"; only add the extra one for other statuses.
                if (profile.dryRun && status.label != profileStatusDisplay("dry_run").label) {
                    StatePill(
                        label = "Dry run",
                        tone = profileStatusDisplay("dry_run").tone,
                        modifier = Modifier.testTag("mailtriage_profile_dry_run_${profile.id}"),
                    )
                }
                StatePill(
                    label = status.label,
                    tone = status.tone,
                    modifier = Modifier.testTag("mailtriage_profile_status_${profile.id}"),
                )
            }
            if (profile.mailbox.isNotBlank()) {
                Text(
                    text = profile.mailbox,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (profile.lastPollAt != null) {
                    Text(
                        text = "Polled",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    RelativeTime(timestamp = profile.lastPollAt)
                } else {
                    Text(
                        text = "Never polled",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (profile.nextPollAt != null) {
                    Text(
                        text = "Next",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    RelativeTime(timestamp = profile.nextPollAt)
                }
            }
            if (!profile.lastError.isNullOrBlank()) {
                Text(
                    text = profile.lastError,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.testTag("mailtriage_profile_error_${profile.id}"),
                )
            }
        }
    }
}

@Composable
private fun CountersCard(
    totals: OverviewTotalsDto,
    onOpenActivity: () -> Unit,
) {
    Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_counters")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Counter("Handled", totals.handled, Modifier.weight(1f))
                Counter("Important", totals.important, Modifier.weight(1f))
                Counter("Not important", totals.notImportant, Modifier.weight(1f))
            }
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Counter("Uncertain", totals.upgraded, Modifier.weight(1f))
                Counter("Needs review", totals.deferred, Modifier.weight(1f))
                Counter("Alerts failed", totals.alertFailed, Modifier.weight(1f))
            }
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Counter("Skipped", totals.skipped, Modifier.weight(1f))
                Counter("Corrections", totals.corrections, Modifier.weight(1f))
                Counter("Agreement", agreementText(totals.agreementRate), Modifier.weight(1f))
            }
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Counter("Median wait", latencyText(totals.medianLatencyMs), Modifier.weight(1f))
            }
            TextButton(
                onClick = onOpenActivity,
                modifier = Modifier.testTag("mailtriage_open_activity"),
            ) {
                Text("See activity")
            }
        }
    }
}

@Composable
private fun Counter(
    label: String,
    value: Int,
    modifier: Modifier = Modifier,
) = CounterTile(label = label, value = value.toString(), modifier = modifier)

@Composable
private fun Counter(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
) = CounterTile(label = label, value = value, modifier = modifier)

@Composable
private fun CounterTile(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
) {
    val colors = LocalBiflokColors.current
    val tone =
        when {
            value == "0" -> MaterialTheme.colorScheme.onSurface
            label == "Important" -> MaterialTheme.colorScheme.primary
            label == "Needs review" -> colors.warn
            label == "Alerts failed" -> colors.bad
            label == "Uncertain" -> colors.info
            else -> MaterialTheme.colorScheme.onSurface
        }
    Column(
        modifier = modifier.clip(RoundedCornerShape(10.dp)).background(colors.raised).padding(horizontal = 10.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(
            text = value,
            style = MaterialTheme.typography.titleLarge,
            fontWeight = FontWeight.Bold,
            color = tone,
        )
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

internal fun agreementText(rate: Double?): String = confidencePct(rate)

/** "% important" of 07 §7.2 item 6; a sender with no counted mail is shown as "—". */
internal fun importantShare(
    important: Int,
    count: Int,
): String = if (count <= 0) "—" else confidencePct(important.toDouble() / count)

internal fun latencyText(medianMs: Long?): String {
    if (medianMs == null) return "—"
    return if (medianMs < 1000) "$medianMs ms" else "${medianMs / 1000}.${(medianMs % 1000) / 100} s"
}

@Composable
private fun ChartCard(
    title: String,
    empty: Boolean,
    emptyText: String,
    content: @Composable ColumnScope.() -> Unit,
) {
    HiveCard(modifier = Modifier.fillMaxWidth()) {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text(text = title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
            if (empty) {
                Text(text = emptyText, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            } else {
                content()
            }
        }
    }
}

/** The range's story in one card: how much needed the person, the split, and the agreement ring. */
@Composable
private fun SummaryHero(
    totals: OverviewTotalsDto,
    range: String,
) {
    val headline =
        if (totals.handled == 0) {
            "No mail handled yet"
        } else {
            "${totals.important} of ${totals.handled} needed you"
        }
    HiveCard(
        modifier = Modifier.fillMaxWidth().testTag("mailtriage_hero"),
        highlight = true,
        contentPadding = 18.dp,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(16.dp)) {
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Eyebrow(text = "Postmaster · ${rangeLabel(range)}")
                Text(text = headline, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
                val extra =
                    buildList {
                        add("${totals.notImportant} handled quietly")
                        if (totals.upgraded > 0) add("${totals.upgraded} uncertain")
                        if (totals.deferred > 0) add("${totals.deferred} waiting for you")
                    }.joinToString(" · ")
                Text(text = extra, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                SplitBar(important = totals.important, quiet = totals.notImportant, modifier = Modifier.padding(top = 4.dp))
                OutcomeLegend()
            }
            AgreementRing(value = totals.agreementRate)
        }
    }
}

@Composable
private fun AttentionCard(
    item: ItemSummaryDto,
    onClick: () -> Unit,
) {
    val decision = decisionDisplay(item.decision)
    Card(
        modifier = Modifier.fillMaxWidth().testTag("mailtriage_attention_${item.id}"),
        onClick = onClick,
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Text(
                text = item.subject?.ifBlank { null } ?: "(No subject)",
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = senderLabel(item.fromName, item.fromAddr).ifBlank { "Unknown sender" },
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                StatePill(label = decision.label, tone = decision.tone)
                if (item.receivedAt != null) RelativeTime(timestamp = item.receivedAt)
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun MailTriageOverviewScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MailTriageOverviewScreen(
            state =
                MailTriageOverviewUiState(
                    loading = false,
                    overview =
                        OverviewDto(
                            profiles =
                                listOf(
                                    OverviewProfileDto(
                                        id = 1,
                                        name = "Personal mail",
                                        status = "active",
                                        mailbox = "me@example.org / INBOX",
                                    ),
                                ),
                            totals = OverviewTotalsDto(handled = 12, important = 3, notImportant = 9),
                        ),
                ),
            onSelectRange = {},
            onRefresh = {},
            onRetry = {},
            onOpenActivity = {},
        )
    }
}
