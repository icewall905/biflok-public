package org.biflok.android.feature.location

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Groups
import androidx.compose.material.icons.outlined.LocationOn
import androidx.compose.material.icons.outlined.Schedule
import androidx.compose.material.icons.outlined.Sync
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.Eyebrow
import org.biflok.android.core.ui.HexIcon
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.SectionTitle
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors

/** What the phone has granted; the route reads it again whenever the screen resumes. */
data class LocationPermissions(
    val foreground: Boolean = false,
    val background: Boolean = false,
)

data class LocationSettingsActions(
    val onSharingChange: (Boolean) -> Unit = {},
    val onIntervalChange: (Int) -> Unit = {},
    val onShareAssistantChange: (Boolean) -> Unit = {},
    val onShareHaChange: (Boolean) -> Unit = {},
    val onToggleViewer: (String) -> Unit = {},
    val onAllowAllTheTime: () -> Unit = {},
    val onOpenAppSettings: () -> Unit = {},
    val onRetry: () -> Unit = {},
)

@Composable
fun LocationSettingsScreen(
    state: LocationSettingsUiState,
    permissions: LocationPermissions,
    actions: LocationSettingsActions,
    modifier: Modifier = Modifier,
) {
    when {
        state.loading && state.server == null -> {
            LoadingList(modifier = modifier.testTag("location_settings_loading"), rows = 4)
            return
        }
        state.server == null && state.error != null -> {
            ErrorState(
                message = state.error,
                onRetry = actions.onRetry,
                modifier = modifier.testTag("location_settings_error"),
            )
            return
        }
    }
    val enabled = !state.saving
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp)
                .testTag("location_settings_screen"),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Eyebrow("Settings")
            Text("Location sharing", style = MaterialTheme.typography.headlineMedium)
            Text(
                text = "Biflok keeps only your newest position, never a history, and only you choose who sees it.",
                style = MaterialTheme.typography.bodyMedium,
                color = LocalBiflokColors.current.muted,
            )
        }
        state.actionError?.let { message ->
            Text(
                text = message,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.testTag("location_action_error"),
            )
        }
        MasterCard(state = state, permissions = permissions, actions = actions, enabled = enabled)
        HiveCard(modifier = Modifier.testTag("location_interval_card")) {
            SectionTitle("How often", icon = Icons.Outlined.Schedule)
            Text(
                text = "The phone sends its position at most this often, and once as soon as sharing starts.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            IntervalChips(selected = state.intervalMinutes, onSelect = actions.onIntervalChange)
        }
        WhoCard(state = state, actions = actions, enabled = enabled)
        RestartCard(permissions = permissions, sharing = state.sharing, onAllowAllTheTime = actions.onAllowAllTheTime)
    }
}

@Composable
private fun MasterCard(
    state: LocationSettingsUiState,
    permissions: LocationPermissions,
    actions: LocationSettingsActions,
    enabled: Boolean,
) {
    HiveCard(highlight = state.sharing, modifier = Modifier.testTag("location_master_card")) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
            modifier =
                Modifier
                    .fillMaxWidth()
                    .clickable(enabled = enabled) { actions.onSharingChange(!state.sharing) },
        ) {
            HexIcon(Icons.Outlined.LocationOn, size = 40.dp, filled = state.sharing)
            Column(modifier = Modifier.weight(1f)) {
                Text("Share my location", style = MaterialTheme.typography.titleMedium)
                Text(
                    text = if (state.sharing) "This phone is sharing" else "Off",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Switch(
                checked = state.sharing,
                onCheckedChange = actions.onSharingChange,
                enabled = enabled,
                modifier = Modifier.testTag("location_sharing_switch"),
            )
        }
        Text(
            text =
                "While it is on, the phone shows a notification and sends where it is to Biflok. " +
                    "Turning it off stops the phone and deletes the stored position.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        if (state.permissionDenied && !permissions.foreground) {
            Text(
                text =
                    "Biflok needs the location permission to share where you are. " +
                        "Allow it in the app's settings, then turn sharing on again.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.testTag("location_permission_hint"),
            )
            TextButton(onClick = actions.onOpenAppSettings) { Text("Open app settings") }
        }
        val last = state.server?.last
        val lastTime = last?.recordedAt ?: last?.receivedAt
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier.testTag("location_last_sent"),
        ) {
            Text(
                text = if (lastTime == null) "Nothing sent yet" else "Last sent",
                style = MaterialTheme.typography.labelMedium,
                color = LocalBiflokColors.current.faint,
            )
            if (lastTime != null) RelativeTime(timestamp = lastTime)
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun IntervalChips(
    selected: Int,
    onSelect: (Int) -> Unit,
) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        LocationIntervals.CHOICES.forEach { minutes ->
            FilterChip(
                selected = minutes == selected,
                onClick = { onSelect(minutes) },
                label = { Text(intervalLabel(minutes)) },
                modifier = Modifier.testTag("location_interval_$minutes"),
            )
        }
    }
}

internal fun intervalLabel(minutes: Int): String = if (minutes == 60) "1 hr" else "$minutes min"

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun WhoCard(
    state: LocationSettingsUiState,
    actions: LocationSettingsActions,
    enabled: Boolean,
) {
    val settings = state.settings
    HiveCard(modifier = Modifier.testTag("location_who_card")) {
        SectionTitle("Who sees it", icon = Icons.Outlined.Groups)
        SwitchRow(
            label = "Let my assistants know where I am",
            supporting = "Only in your own conversations on a trusted, personal channel.",
            checked = settings.shareAssistant,
            onCheckedChange = actions.onShareAssistantChange,
            enabled = enabled,
            tag = "location_share_assistant",
        )
        SwitchRow(
            label = "Share with Home Assistant",
            supporting = "As a device tracker for you, for zones and automations.",
            checked = settings.shareHa,
            onCheckedChange = actions.onShareHaChange,
            enabled = enabled,
            tag = "location_share_ha",
        )
        Text("Share with", style = MaterialTheme.typography.titleSmall)
        val people = state.server?.people.orEmpty()
        if (people.isEmpty()) {
            Text(
                text = "Nobody else in the household yet.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        } else {
            Text(
                text = "They see you on their Tracker page.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                people.forEach { person ->
                    FilterChip(
                        selected = person.key in settings.viewers,
                        onClick = { actions.onToggleViewer(person.key) },
                        enabled = enabled,
                        label = { Text(person.name) },
                        modifier = Modifier.testTag("location_viewer_${person.key}"),
                    )
                }
            }
        }
    }
}

@Composable
private fun RestartCard(
    permissions: LocationPermissions,
    sharing: Boolean,
    onAllowAllTheTime: () -> Unit,
) {
    if (!permissions.foreground) return
    HiveCard(modifier = Modifier.testTag("location_restart_card")) {
        SectionTitle("After a restart", icon = Icons.Outlined.Sync)
        if (permissions.background) {
            Text(
                text = "Allowed all the time: sharing picks up again by itself after the phone restarts.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        } else {
            Text(
                text =
                    "Sharing picks up again the next time you open Biflok. To have it resume as soon as " +
                        "the phone restarts, allow location all the time. Nothing else changes.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            OutlinedButton(
                onClick = onAllowAllTheTime,
                enabled = sharing,
                modifier = Modifier.heightIn(min = 48.dp).testTag("location_allow_all_the_time"),
            ) {
                Text("Allow all the time")
            }
        }
    }
}

@Composable
private fun SwitchRow(
    label: String,
    supporting: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    enabled: Boolean,
    tag: String,
) {
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp)
                .clickable(enabled = enabled) { onCheckedChange(!checked) }
                .padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(text = label, style = MaterialTheme.typography.bodyLarge)
            Text(
                text = supporting,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Switch(
            checked = checked,
            onCheckedChange = onCheckedChange,
            enabled = enabled,
            modifier = Modifier.testTag(tag),
        )
    }
}

@Preview(showBackground = true)
@Composable
private fun LocationSettingsScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        LocationSettingsScreen(
            state =
                LocationSettingsUiState(
                    loading = false,
                    localSharing = true,
                    server =
                        LocationStateDto(
                            settings = LocationSettingsDto(sharing = true, shareHa = true, viewers = listOf("ava")),
                            people = listOf(LocationPersonDto("ava", "Ava"), LocationPersonDto("bo", "Bo")),
                        ),
                ),
            permissions = LocationPermissions(foreground = true),
            actions = LocationSettingsActions(),
        )
    }
}
