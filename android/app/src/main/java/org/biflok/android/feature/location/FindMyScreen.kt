package org.biflok.android.feature.location

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.BatteryStd
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.Map
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.Eyebrow
import org.biflok.android.core.ui.HexagonShape
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors
import java.util.Locale

/** "At home", or how far from home; null without a home zone. */
internal fun homeStatus(person: FoundPersonDto): String? {
    if (person.atHome == true) return "At home"
    val meters = person.distanceHomeM ?: return null
    return when {
        meters < 1_000 -> "${meters.toInt()} m from home"
        meters < 100_000 -> String.format(Locale.ROOT, "%.1f km from home", meters / 1_000)
        else -> "${(meters / 1_000).toInt()} km from home"
    }
}

internal fun initialOf(name: String): String =
    name
        .trim()
        .firstOrNull()
        ?.uppercaseChar()
        ?.toString() ?: "?"

/**
 * Where the household's people are: a map with one comb-cell marker per person who shares with
 * you, and the list under it. [map] is the osmdroid map; tests pass a placeholder.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun FindMyScreen(
    state: FindMyUiState,
    onRefresh: () -> Unit,
    onSelect: (String) -> Unit,
    onOpenLocationSettings: () -> Unit,
    modifier: Modifier = Modifier,
    map: @Composable (Modifier) -> Unit = { mapModifier ->
        FindMyMap(
            people = state.people,
            home = state.home,
            selectedKey = state.selectedKey,
            focusVersion = state.focusVersion,
            onSelect = onSelect,
            modifier = mapModifier,
        )
    },
) {
    Column(modifier = modifier.fillMaxSize().testTag("find_my_screen")) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 16.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Eyebrow("Household")
                Text("Tracker", style = MaterialTheme.typography.headlineMedium)
            }
            IconButton(onClick = onRefresh, modifier = Modifier.testTag("find_my_refresh")) {
                Icon(Icons.Outlined.Refresh, contentDescription = "Refresh")
            }
        }
        when {
            state.loading && !state.loaded -> {
                LoadingList(modifier = Modifier.testTag("find_my_loading"), rows = 3)
                return@Column
            }
            !state.loaded && state.error != null -> {
                ErrorState(message = state.error, onRetry = onRefresh, modifier = Modifier.testTag("find_my_error"))
                return@Column
            }
            state.people.isEmpty() -> {
                EmptyState(
                    title = "Nobody to show yet",
                    message =
                        "When someone in the household shares their location with you, they show up here. " +
                            "Share yours from Location sharing.",
                    icon = Icons.Outlined.Map,
                    actionLabel = "Location sharing",
                    onAction = onOpenLocationSettings,
                    modifier = Modifier.testTag("find_my_empty"),
                )
                return@Column
            }
        }
        val c = LocalBiflokColors.current
        val shape = MaterialTheme.shapes.large
        Box(
            modifier =
                Modifier
                    .weight(0.55f)
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp)
                    .clip(shape)
                    .border(BorderStroke(1.dp, c.line), shape),
        ) {
            map(Modifier.fillMaxSize())
        }
        if (state.error != null) {
            Text(
                text = state.error,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp).testTag("find_my_inline_error"),
            )
        }
        PullToRefreshBox(
            isRefreshing = state.refreshing,
            onRefresh = onRefresh,
            modifier = Modifier.weight(0.45f).fillMaxWidth(),
        ) {
            LazyColumn(
                modifier = Modifier.fillMaxSize().testTag("find_my_list"),
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                items(state.people, key = { it.key }) { person ->
                    PersonRow(
                        person = person,
                        selected = person.key == state.selectedKey,
                        onClick = { onSelect(person.key) },
                    )
                }
            }
        }
    }
}

@Composable
private fun PersonRow(
    person: FoundPersonDto,
    selected: Boolean,
    onClick: () -> Unit,
) {
    val c = LocalBiflokColors.current
    HiveCard(
        onClick = onClick,
        highlight = selected,
        contentPadding = 12.dp,
        modifier = Modifier.testTag("find_my_person_${person.key}"),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            val hex = HexagonShape(cornerFraction = 0.18f)
            Box(
                modifier =
                    Modifier
                        .size(40.dp)
                        .clip(hex)
                        .background(MaterialTheme.colorScheme.primary),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    text = initialOf(person.name),
                    style = MaterialTheme.typography.titleMedium,
                    color = MaterialTheme.colorScheme.onPrimary,
                )
            }
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = if (person.self) "${person.name} (you)" else person.name,
                    style = MaterialTheme.typography.titleMedium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    homeStatus(person)?.let { status ->
                        if (person.atHome == true) {
                            Icon(
                                Icons.Outlined.Home,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.primary,
                                modifier = Modifier.size(14.dp),
                            )
                        }
                        Text(status, style = MaterialTheme.typography.bodySmall, color = c.muted)
                    }
                    person.batteryPct?.let { pct ->
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(
                                Icons.Outlined.BatteryStd,
                                contentDescription = "Battery",
                                tint = if (pct <= 15) c.warn else c.faint,
                                modifier = Modifier.size(14.dp),
                            )
                            Text("$pct%", style = MaterialTheme.typography.bodySmall, color = c.muted)
                        }
                    }
                }
            }
            person.recordedAt?.let { RelativeTime(timestamp = it) }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun FindMyScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        FindMyScreen(
            state =
                FindMyUiState(
                    loading = false,
                    loaded = true,
                    people =
                        listOf(
                            FoundPersonDto(
                                key = "hugo",
                                name = "Hugo",
                                self = true,
                                lat = 48.85,
                                lon = 2.34,
                                batteryPct = 81,
                                recordedAt = "2026-12-18T10:02:00Z",
                                atHome = true,
                                distanceHomeM = 40.0,
                            ),
                        ),
                ),
            onRefresh = {},
            onSelect = {},
            onOpenLocationSettings = {},
        )
    }
}
