package org.biflok.android.feature.settings

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.LocationOn
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.nav.BottomTab
import org.biflok.android.core.nav.consoleUrl
import org.biflok.android.core.nav.openConsoleInBrowser
import org.biflok.android.core.settings.NotificationToggles
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.ConfirmDialog
import org.biflok.android.core.ui.ConfirmTone
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.HexIcon
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.feature.assist.AssistantCard

@Composable
fun SettingsScreen(
    state: SettingsUiState,
    onServerUrlChange: (String) -> Unit,
    onSaveServerUrl: () -> Unit,
    onAppLockChange: (Boolean) -> Unit,
    onNotificationTogglesChange: (NotificationToggles) -> Unit,
    onPollIntervalChange: (Int) -> Unit,
    onRetryAccount: () -> Unit,
    onDisplayNameChange: (String) -> Unit,
    onLanguageChange: (String) -> Unit,
    onSaveProfile: () -> Unit,
    onPrefLanguageChange: (String) -> Unit,
    onPrefUnitsChange: (String) -> Unit,
    onSavePreferences: () -> Unit,
    onAssistantChoiceChange: (String) -> Unit,
    onSaveAssistant: () -> Unit,
    onRetryDesktop: () -> Unit,
    onDesktopRemoteEnabledChange: (Boolean) -> Unit,
    onDesktopMaxStepsChange: (String) -> Unit,
    onRequestDesktopSave: () -> Unit,
    onConfirmDesktopSave: () -> Unit,
    onCancelDesktopSave: () -> Unit,
    onOpenAbout: () -> Unit,
    modifier: Modifier = Modifier,
    onOpenConsole: ((String) -> Unit)? = null,
    onBottomTabsChange: (List<BottomTab>) -> Unit = {},
    onWidgetDetailsChange: (Boolean) -> Unit = {},
    onOpenLocationSharing: (() -> Unit)? = null,
    isDarkTheme: Boolean = androidx.compose.foundation.isSystemInDarkTheme(),
) {
    val context = LocalContext.current
    val openConsole = onOpenConsole ?: { url -> openConsoleInBrowser(context, url) }
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp)
                .testTag("settings_screen"),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Text(
            text = "Settings",
            style = MaterialTheme.typography.headlineMedium,
        )
        AppSettingsCard(
            state = state,
            isDarkTheme = isDarkTheme,
            onServerUrlChange = onServerUrlChange,
            onSaveServerUrl = onSaveServerUrl,
            onAppLockChange = onAppLockChange,
            onWidgetDetailsChange = onWidgetDetailsChange,
            onNotificationTogglesChange = onNotificationTogglesChange,
            onPollIntervalChange = onPollIntervalChange,
        )
        BottomBarCard(
            chosen = state.bottomTabs,
            isAdmin = state.isAdmin,
            onChange = onBottomTabsChange,
        )
        AssistantCard()
        if (onOpenLocationSharing != null) {
            LocationSharingCard(onOpen = onOpenLocationSharing)
        }
        AccountCard(
            state = state,
            onRetryAccount = onRetryAccount,
            onDisplayNameChange = onDisplayNameChange,
            onLanguageChange = onLanguageChange,
            onSaveProfile = onSaveProfile,
            onPrefLanguageChange = onPrefLanguageChange,
            onPrefUnitsChange = onPrefUnitsChange,
            onSavePreferences = onSavePreferences,
            onAssistantChoiceChange = onAssistantChoiceChange,
            onSaveAssistant = onSaveAssistant,
        )
        if (state.isAdmin) {
            DesktopAdminCard(
                state = state,
                onRetryDesktop = onRetryDesktop,
                onDesktopRemoteEnabledChange = onDesktopRemoteEnabledChange,
                onDesktopMaxStepsChange = onDesktopMaxStepsChange,
                onRequestDesktopSave = onRequestDesktopSave,
                onConfirmDesktopSave = onConfirmDesktopSave,
                onCancelDesktopSave = onCancelDesktopSave,
            )
        }
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(
                    text = "Everything else",
                    style = MaterialTheme.typography.titleMedium,
                )
                Text(
                    text = "Models, Home Assistant, Matrix and other admin sections stay in the web console.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Button(
                    onClick = { openConsole(consoleUrl(state.serverUrl)) },
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("open_console_button"),
                ) {
                    Text("Open console in browser")
                }
                OutlinedButton(
                    onClick = onOpenAbout,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("open_about_button"),
                ) {
                    Text("About Biflok")
                }
            }
        }
    }
    if (state.desktopConfirmPending) {
        ConfirmDialog(
            title = "Change Desktop settings?",
            message = desktopConfirmMessage(state),
            confirmLabel = "Save changes",
            onConfirm = onConfirmDesktopSave,
            onDismiss = onCancelDesktopSave,
            tone = ConfirmTone.Outward,
        )
    }
}

internal fun desktopConfirmMessage(state: SettingsUiState): String {
    val desktop = state.desktop
    val supportsRemote = desktop?.supportsRemoteSwitch == true
    val remoteChanged =
        supportsRemote &&
            state.desktopRemoteEnabledDraft != (desktop.remoteEnabled ?: true)
    val maxSteps = state.desktopMaxStepsDraft.toIntOrNull()
    val stepsChanged = desktop != null && maxSteps != null && maxSteps != desktop.maxSteps
    val parts =
        buildList {
            if (remoteChanged) {
                val remoteLabel = if (state.desktopRemoteEnabledDraft) "allowed" else "blocked"
                add("Phone remote control will be $remoteLabel")
            }
            if (stepsChanged) add("a turn may take at most $maxSteps steps")
        }
    if (parts.isEmpty()) return "Save these Desktop settings?"
    return parts.joinToString(" and ").replaceFirstChar { it.uppercase() } + "."
}

@Composable
private fun AppSettingsCard(
    state: SettingsUiState,
    isDarkTheme: Boolean,
    onServerUrlChange: (String) -> Unit,
    onSaveServerUrl: () -> Unit,
    onAppLockChange: (Boolean) -> Unit,
    onWidgetDetailsChange: (Boolean) -> Unit,
    onNotificationTogglesChange: (NotificationToggles) -> Unit,
    onPollIntervalChange: (Int) -> Unit,
) {
    Card(modifier = Modifier.fillMaxWidth().testTag("app_settings_card")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                text = "App settings",
                style = MaterialTheme.typography.titleMedium,
            )
            OutlinedTextField(
                value = state.serverUrlInput,
                onValueChange = onServerUrlChange,
                label = { Text("Server URL") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                isError = state.serverUrlError != null,
                modifier = Modifier.fillMaxWidth().testTag("settings_server_url_field"),
            )
            if (state.serverUrlError != null) {
                Text(
                    text = state.serverUrlError,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.testTag("settings_server_url_error"),
                )
            }
            if (state.serverUrlMessage != null) {
                Text(
                    text = state.serverUrlMessage,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.secondary,
                    modifier = Modifier.testTag("settings_server_url_message"),
                )
            }
            Button(
                onClick = onSaveServerUrl,
                modifier = Modifier.heightIn(min = 48.dp).testTag("settings_save_server_url"),
            ) {
                Text("Save server URL")
            }
            ToggleRow(
                label = "App lock",
                supporting = "Ask for biometrics when the app opens.",
                checked = state.appLockEnabled,
                onCheckedChange = onAppLockChange,
                tag = "app_lock_toggle",
            )
            ToggleRow(
                label = "Show details in widgets",
                supporting = "Off: home screen widgets show only counts. App lock does not cover widgets.",
                checked = state.widgetDetails,
                onCheckedChange = onWidgetDetailsChange,
                tag = "widget_details_toggle",
            )
            Text(
                text = "Notifications",
                style = MaterialTheme.typography.titleSmall,
            )
            ToggleRow(
                label = "Desktop",
                supporting = "Desktop Bee turns and confirmations.",
                checked = state.notifications.desktop,
                onCheckedChange = {
                    onNotificationTogglesChange(state.notifications.copy(desktop = it))
                },
                tag = "notify_desktop_toggle",
            )
            ToggleRow(
                label = "Mail",
                supporting = "Important mail from Postmaster.",
                checked = state.notifications.mail,
                onCheckedChange = {
                    onNotificationTogglesChange(state.notifications.copy(mail = it))
                },
                tag = "notify_mail_toggle",
            )
            ToggleRow(
                label = "Mentions",
                supporting = "Board replies, mentions and private messages.",
                checked = state.notifications.mentions,
                onCheckedChange = {
                    onNotificationTogglesChange(state.notifications.copy(mentions = it))
                },
                tag = "notify_mentions_toggle",
            )
            ToggleRow(
                label = "Research",
                supporting = "Finished or failed research.",
                checked = state.notifications.research,
                onCheckedChange = {
                    onNotificationTogglesChange(state.notifications.copy(research = it))
                },
                tag = "notify_research_toggle",
            )
            ToggleRow(
                label = "Runs",
                supporting = "Team runs and automation failures.",
                checked = state.notifications.runs,
                onCheckedChange = {
                    onNotificationTogglesChange(state.notifications.copy(runs = it))
                },
                tag = "notify_runs_toggle",
            )
            ToggleRow(
                label = "Reminders",
                supporting = "Reminders and daily digests.",
                checked = state.notifications.reminders,
                onCheckedChange = {
                    onNotificationTogglesChange(state.notifications.copy(reminders = it))
                },
                tag = "notify_reminders_toggle",
            )
            Text(
                text = "Poll interval",
                style = MaterialTheme.typography.titleSmall,
            )
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                SettingsViewModel.POLL_INTERVAL_OPTIONS.forEach { minutes ->
                    FilterChip(
                        selected = state.pollIntervalMinutes == minutes,
                        onClick = { onPollIntervalChange(minutes) },
                        label = { Text("$minutes min") },
                        modifier = Modifier.heightIn(min = 48.dp).testTag("poll_interval_$minutes"),
                    )
                }
            }
            Column(
                modifier = Modifier.fillMaxWidth().testTag("theme_readonly"),
                verticalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                Text(
                    text = "Theme",
                    style = MaterialTheme.typography.bodyLarge,
                )
                Text(
                    text =
                        "Follows the system setting (" +
                            (if (isDarkTheme) "dark" else "light") + ").",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
private fun AccountCard(
    state: SettingsUiState,
    onRetryAccount: () -> Unit,
    onDisplayNameChange: (String) -> Unit,
    onLanguageChange: (String) -> Unit,
    onSaveProfile: () -> Unit,
    onPrefLanguageChange: (String) -> Unit,
    onPrefUnitsChange: (String) -> Unit,
    onSavePreferences: () -> Unit,
    onAssistantChoiceChange: (String) -> Unit,
    onSaveAssistant: () -> Unit,
) {
    Card(modifier = Modifier.fillMaxWidth().testTag("account_card")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                text = "Account",
                style = MaterialTheme.typography.titleMedium,
            )
            if (state.accountLoading) {
                LoadingList(modifier = Modifier.testTag("account_loading"), rows = 2)
                return@Column
            }
            ProfileSection(
                state = state,
                onRetryAccount = onRetryAccount,
                onDisplayNameChange = onDisplayNameChange,
                onLanguageChange = onLanguageChange,
                onSaveProfile = onSaveProfile,
            )
            PreferencesSection(
                state = state,
                onRetryAccount = onRetryAccount,
                onPrefLanguageChange = onPrefLanguageChange,
                onPrefUnitsChange = onPrefUnitsChange,
                onSavePreferences = onSavePreferences,
            )
            AssistantSection(
                state = state,
                onRetryAccount = onRetryAccount,
                onAssistantChoiceChange = onAssistantChoiceChange,
                onSaveAssistant = onSaveAssistant,
            )
            ChannelsSection(state = state, onRetryAccount = onRetryAccount)
        }
    }
}

@Composable
private fun ProfileSection(
    state: SettingsUiState,
    onRetryAccount: () -> Unit,
    onDisplayNameChange: (String) -> Unit,
    onLanguageChange: (String) -> Unit,
    onSaveProfile: () -> Unit,
) {
    Text(
        text = "Profile",
        style = MaterialTheme.typography.titleSmall,
    )
    if (state.profileError != null) {
        ErrorState(
            title = "Profile unavailable",
            message = state.profileError,
            onRetry = onRetryAccount,
            modifier = Modifier.testTag("profile_error"),
        )
    } else if (state.profile != null) {
        OutlinedTextField(
            value = state.displayNameDraft,
            onValueChange = onDisplayNameChange,
            label = { Text("Display name") },
            singleLine = true,
            enabled = !state.profileSaving,
            modifier = Modifier.fillMaxWidth().testTag("display_name_field"),
        )
        OutlinedTextField(
            value = state.languageDraft,
            onValueChange = onLanguageChange,
            label = { Text("Language") },
            supportingText = { Text("Such as da or en. Leave blank to match the question.") },
            singleLine = true,
            enabled = !state.profileSaving,
            modifier = Modifier.fillMaxWidth().testTag("profile_language_field"),
        )
        if (state.profileSaveError != null) {
            SaveError(
                message = state.profileSaveError,
                onRetry = onSaveProfile,
                tag = "profile_save_error",
            )
        }
        if (state.profileMessage != null) {
            Text(
                text = state.profileMessage,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.secondary,
                modifier = Modifier.testTag("profile_save_message"),
            )
        }
        Button(
            onClick = onSaveProfile,
            enabled = !state.profileSaving,
            modifier = Modifier.heightIn(min = 48.dp).testTag("save_profile_button"),
        ) {
            Text(if (state.profileSaving) "Saving…" else "Save profile")
        }
    }
}

@Composable
private fun PreferencesSection(
    state: SettingsUiState,
    onRetryAccount: () -> Unit,
    onPrefLanguageChange: (String) -> Unit,
    onPrefUnitsChange: (String) -> Unit,
    onSavePreferences: () -> Unit,
) {
    Text(
        text = "Reply preferences",
        style = MaterialTheme.typography.titleSmall,
    )
    if (state.preferencesError != null) {
        ErrorState(
            title = "Preferences unavailable",
            message = state.preferencesError,
            onRetry = onRetryAccount,
            modifier = Modifier.testTag("preferences_error"),
        )
    } else if (state.preferences != null) {
        OutlinedTextField(
            value = state.prefLanguageDraft,
            onValueChange = onPrefLanguageChange,
            label = { Text("Reply language") },
            supportingText = { Text("Language code such as da or en. Blank clears it.") },
            singleLine = true,
            enabled = !state.preferencesSaving,
            modifier = Modifier.fillMaxWidth().testTag("pref_language_field"),
        )
        Text(
            text = "Units",
            style = MaterialTheme.typography.bodyMedium,
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf("metric", "imperial", "standard").forEach { units ->
                FilterChip(
                    selected = state.prefUnitsDraft == units,
                    onClick = {
                        onPrefUnitsChange(if (state.prefUnitsDraft == units) "" else units)
                    },
                    label = { Text(units.replaceFirstChar { it.uppercase() }) },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("pref_units_$units"),
                )
            }
        }
        if (state.preferencesSaveError != null) {
            SaveError(
                message = state.preferencesSaveError,
                onRetry = onSavePreferences,
                tag = "preferences_save_error",
            )
        }
        if (state.preferencesMessage != null) {
            Text(
                text = state.preferencesMessage,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.secondary,
                modifier = Modifier.testTag("preferences_save_message"),
            )
        }
        Button(
            onClick = onSavePreferences,
            enabled = !state.preferencesSaving,
            modifier = Modifier.heightIn(min = 48.dp).testTag("save_preferences_button"),
        ) {
            Text(if (state.preferencesSaving) "Saving…" else "Save preferences")
        }
    }
}

@Composable
private fun AssistantSection(
    state: SettingsUiState,
    onRetryAccount: () -> Unit,
    onAssistantChoiceChange: (String) -> Unit,
    onSaveAssistant: () -> Unit,
) {
    Text(
        text = "Preferred assistant",
        style = MaterialTheme.typography.titleSmall,
    )
    if (state.assistantError != null) {
        ErrorState(
            title = "Assistant unavailable",
            message = state.assistantError,
            onRetry = onRetryAccount,
            modifier = Modifier.testTag("assistant_error"),
        )
    } else if (state.assistant != null) {
        if (state.assistant.options.isEmpty()) {
            Text(
                text = "No assistant choices are available on this server.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        } else {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                state.assistant.options.forEach { option ->
                    FilterChip(
                        selected = state.assistantChoiceDraft == option.id,
                        onClick = { onAssistantChoiceChange(option.id) },
                        label = { Text(option.name.ifBlank { option.id }) },
                        enabled = !state.assistantSaving,
                        modifier =
                            Modifier
                                .heightIn(min = 48.dp)
                                .testTag("assistant_option_${option.id}"),
                    )
                }
            }
        }
        if (state.assistantSaveError != null) {
            SaveError(
                message = state.assistantSaveError,
                onRetry = onSaveAssistant,
                tag = "assistant_save_error",
            )
        }
        if (state.assistantMessage != null) {
            Text(
                text = state.assistantMessage,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.secondary,
                modifier = Modifier.testTag("assistant_save_message"),
            )
        }
        Button(
            onClick = onSaveAssistant,
            enabled = !state.assistantSaving,
            modifier = Modifier.heightIn(min = 48.dp).testTag("save_assistant_button"),
        ) {
            Text(if (state.assistantSaving) "Saving…" else "Save assistant")
        }
    }
}

@Composable
private fun ChannelsSection(
    state: SettingsUiState,
    onRetryAccount: () -> Unit,
) {
    Text(
        text = "Channels",
        style = MaterialTheme.typography.titleSmall,
    )
    if (state.channelsError != null) {
        ErrorState(
            title = "Channels unavailable",
            message = state.channelsError,
            onRetry = onRetryAccount,
            modifier = Modifier.testTag("channels_error"),
        )
    } else if (state.channels != null) {
        if (state.channels.channels.isEmpty()) {
            Text(
                text = "No notification channels are connected.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.testTag("channels_empty"),
            )
        } else {
            state.channels.channels.forEach { channel ->
                val suffix = if (channel.enabled) "" else " (paused)"
                Text(
                    text = "${channel.kind}: ${channel.target}$suffix",
                    style = MaterialTheme.typography.bodySmall,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.testTag("channel_${channel.kind}_${channel.target}"),
                )
            }
        }
    }
}

@Composable
private fun DesktopAdminCard(
    state: SettingsUiState,
    onRetryDesktop: () -> Unit,
    onDesktopRemoteEnabledChange: (Boolean) -> Unit,
    onDesktopMaxStepsChange: (String) -> Unit,
    onRequestDesktopSave: () -> Unit,
    onConfirmDesktopSave: () -> Unit,
    onCancelDesktopSave: () -> Unit,
) {
    Card(modifier = Modifier.fillMaxWidth().testTag("desktop_card")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                text = "Desktop remote control",
                style = MaterialTheme.typography.titleMedium,
            )
            Text(
                text = "Admin only. The kill switch refuses every phone desktop session when off.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            when {
                state.desktopLoading -> {
                    LoadingList(modifier = Modifier.testTag("desktop_loading"), rows = 2)
                }
                state.desktopError != null -> {
                    ErrorState(
                        title = "Desktop settings unavailable",
                        message = state.desktopError,
                        onRetry = onRetryDesktop,
                        modifier = Modifier.testTag("desktop_error"),
                    )
                }
                state.desktop != null -> {
                    if (state.desktop.supportsRemoteSwitch) {
                        ToggleRow(
                            label = "Allow remote control from my phone",
                            supporting = "remote_enabled",
                            checked = state.desktopRemoteEnabledDraft,
                            onCheckedChange = onDesktopRemoteEnabledChange,
                            tag = "desktop_remote_toggle",
                            enabled = !state.desktopSaving,
                        )
                    } else {
                        Text(
                            text = "This server does not expose remote_enabled yet.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.testTag("desktop_remote_unsupported"),
                        )
                    }
                    OutlinedTextField(
                        value = state.desktopMaxStepsDraft,
                        onValueChange = onDesktopMaxStepsChange,
                        label = { Text("Max steps per turn") },
                        supportingText = {
                            Text(
                                "Between ${DesktopSettings.MIN_STEPS} and ${DesktopSettings.MAX_STEPS}.",
                            )
                        },
                        singleLine = true,
                        enabled = !state.desktopSaving,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        modifier = Modifier.fillMaxWidth().testTag("desktop_max_steps_field"),
                    )
                    if (state.desktopSaveError != null) {
                        SaveError(
                            message = state.desktopSaveError,
                            onRetry = onRequestDesktopSave,
                            tag = "desktop_save_error",
                        )
                    }
                    if (state.desktopMessage != null) {
                        Text(
                            text = state.desktopMessage,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.secondary,
                            modifier = Modifier.testTag("desktop_save_message"),
                        )
                    }
                    Button(
                        onClick = onRequestDesktopSave,
                        enabled = !state.desktopSaving,
                        modifier = Modifier.heightIn(min = 48.dp).testTag("desktop_save_button"),
                    ) {
                        Text(if (state.desktopSaving) "Saving…" else "Save Desktop settings")
                    }
                }
            }
        }
    }
}

@Composable
private fun ToggleRow(
    label: String,
    supporting: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    tag: String,
    enabled: Boolean = true,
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
            Text(
                text = label,
                style = MaterialTheme.typography.bodyLarge,
            )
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

@Composable
private fun LocationSharingCard(onOpen: () -> Unit) {
    HiveCard(onClick = onOpen, modifier = Modifier.testTag("location_sharing_card")) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            HexIcon(Icons.Outlined.LocationOn, size = 40.dp)
            Column(modifier = Modifier.weight(1f)) {
                Text("Location sharing", style = MaterialTheme.typography.titleMedium)
                Text(
                    text = "Share where you are with your assistants, Home Assistant and your people.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Icon(
                Icons.AutoMirrored.Outlined.KeyboardArrowRight,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun SaveError(
    message: String,
    onRetry: () -> Unit,
    tag: String,
) {
    Column(
        modifier = Modifier.fillMaxWidth().testTag(tag),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(
            text = message,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
        )
        TextButton(
            onClick = onRetry,
            modifier = Modifier.heightIn(min = 48.dp).testTag("${tag}_retry"),
        ) {
            Text("Retry")
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun SettingsScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        SettingsScreen(
            state =
                SettingsUiState(
                    serverUrl = "https://biflok.example",
                    serverUrlInput = "https://biflok.example",
                    accountLoading = false,
                    isAdmin = true,
                    desktop =
                        DesktopSettings(
                            raw = kotlinx.serialization.json.JsonObject(emptyMap()),
                            dto = DesktopSettingsDto(remoteEnabled = true),
                        ),
                ),
            onServerUrlChange = {},
            onSaveServerUrl = {},
            onAppLockChange = {},
            onNotificationTogglesChange = {},
            onPollIntervalChange = {},
            onRetryAccount = {},
            onDisplayNameChange = {},
            onLanguageChange = {},
            onSaveProfile = {},
            onPrefLanguageChange = {},
            onPrefUnitsChange = {},
            onSavePreferences = {},
            onAssistantChoiceChange = {},
            onSaveAssistant = {},
            onRetryDesktop = {},
            onDesktopRemoteEnabledChange = {},
            onDesktopMaxStepsChange = {},
            onRequestDesktopSave = {},
            onConfirmDesktopSave = {},
            onCancelDesktopSave = {},
            onOpenConsole = {},
            onOpenAbout = {},
        )
    }
}
