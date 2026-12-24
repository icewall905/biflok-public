package org.biflok.android.feature.mailtriage

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Inventory
import androidx.compose.material.icons.outlined.Notifications
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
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
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors
import java.util.Locale

/**
 * Settings of one profile (07 §7.5): criteria, dry run, enabled, threshold and channels are
 * editable; the mailbox and folder are read-only with "Change on the web" because choosing IMAP
 * accounts and folders is the console's job in v1. The Mail cache card edits the person's cache
 * window (3, 6, 12 default or 24 months) independently of profiles, including when no profile
 * exists yet.
 */
@Composable
fun MailTriageSettingsScreen(
    state: MailTriageSettingsUiState,
    onSelectProfile: (Long) -> Unit,
    onEdit: ((MailTriageProfileForm) -> MailTriageProfileForm) -> Unit,
    onRetry: () -> Unit,
    onRetryProfile: () -> Unit,
    onSave: () -> Unit,
    modifier: Modifier = Modifier,
    onBack: () -> Unit = {},
    onChangeOnTheWeb: () -> Unit = {},
    onSelectTab: (MailTab) -> Unit = {},
    onSelectCacheMonths: (Int) -> Unit = {},
    onSaveCache: () -> Unit = {},
    mailNotifications: Boolean = true,
    onMailNotificationsChange: (Boolean) -> Unit = {},
) {
    val form = state.form
    Column(modifier = modifier.fillMaxSize()) {
        // The Mail screen's top tabs (04 §4.6); this is Settings.
        MailTopTabs(
            selected = MailTab.Settings,
            onSelect = onSelectTab,
            modifier = Modifier.padding(start = 16.dp, top = 16.dp, end = 16.dp),
        )
        Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
            when {
                state.loading && state.profiles.isEmpty() -> {
                    LoadingList(
                        modifier = Modifier.fillMaxSize().testTag("mailtriage_settings_loading"),
                        rows = 4,
                    )
                }
                state.error != null && state.profiles.isEmpty() -> {
                    ErrorState(
                        message = state.error,
                        onRetry = onRetry,
                        modifier = Modifier.fillMaxSize().testTag("mailtriage_settings_error"),
                    )
                }
                state.profiles.isEmpty() -> {
                    SettingsEmpty(
                        state = state,
                        onBack = onBack,
                        onChangeOnTheWeb = onChangeOnTheWeb,
                        onSelectCacheMonths = onSelectCacheMonths,
                        onSaveCache = onSaveCache,
                        mailNotifications = mailNotifications,
                        onMailNotificationsChange = onMailNotificationsChange,
                    )
                }
                form == null && state.loadingProfile -> {
                    LoadingList(
                        modifier = Modifier.fillMaxSize().testTag("mailtriage_settings_loading"),
                        rows = 4,
                    )
                }
                form == null -> {
                    ErrorState(
                        message = state.profileError ?: "This mailbox is not available.",
                        onRetry = onRetryProfile,
                        modifier = Modifier.fillMaxSize().testTag("mailtriage_settings_error"),
                    )
                }
                else -> {
                    SettingsForm(
                        state = state,
                        form = form,
                        onEdit = onEdit,
                        onSelectProfile = onSelectProfile,
                        onRetry = onRetry,
                        onRetryProfile = onRetryProfile,
                        onSave = onSave,
                        onBack = onBack,
                        onChangeOnTheWeb = onChangeOnTheWeb,
                        onSelectCacheMonths = onSelectCacheMonths,
                        onSaveCache = onSaveCache,
                        mailNotifications = mailNotifications,
                        onMailNotificationsChange = onMailNotificationsChange,
                    )
                }
            }
        }
    }
}

@Composable
private fun SettingsEmpty(
    state: MailTriageSettingsUiState,
    onBack: () -> Unit,
    onChangeOnTheWeb: () -> Unit,
    onSelectCacheMonths: (Int) -> Unit,
    onSaveCache: () -> Unit,
    mailNotifications: Boolean,
    onMailNotificationsChange: (Boolean) -> Unit,
) {
    LazyColumn(
        modifier = Modifier.fillMaxSize().testTag("mailtriage_settings"),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item(key = "header") {
            Text(text = "Mail settings", style = MaterialTheme.typography.headlineSmall)
        }
        item(key = "empty") {
            EmptyState(
                title = "No mailbox yet",
                message = "Set up a mailbox on the web, then Postmaster's settings show here.",
                actionLabel = "Change on the web",
                onAction = onChangeOnTheWeb,
                modifier = Modifier.testTag("mailtriage_settings_empty"),
            )
        }
        item(key = "cache") {
            CacheWindowCard(
                state = state,
                onSelectCacheMonths = onSelectCacheMonths,
                onSaveCache = onSaveCache,
            )
        }
        item(key = "notifications") {
            MailNotificationsCard(
                mailNotifications = mailNotifications,
                onMailNotificationsChange = onMailNotificationsChange,
            )
        }
        item(key = "back") {
            TextButton(onClick = onBack, modifier = Modifier.testTag("mailtriage_settings_back")) {
                Text("Back")
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SettingsForm(
    state: MailTriageSettingsUiState,
    form: MailTriageProfileForm,
    onEdit: ((MailTriageProfileForm) -> MailTriageProfileForm) -> Unit,
    onSelectProfile: (Long) -> Unit,
    onRetry: () -> Unit,
    onRetryProfile: () -> Unit,
    onSave: () -> Unit,
    onBack: () -> Unit,
    onChangeOnTheWeb: () -> Unit,
    onSelectCacheMonths: (Int) -> Unit,
    onSaveCache: () -> Unit,
    mailNotifications: Boolean,
    onMailNotificationsChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    val busy = state.saving || state.loadingProfile || state.cacheSaving
    LazyColumn(
        modifier = modifier.fillMaxSize().testTag("mailtriage_settings"),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item(key = "header") {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    TextButton(onClick = onBack, modifier = Modifier.testTag("mailtriage_settings_back")) {
                        Text("Back")
                    }
                    TextButton(
                        onClick = onSave,
                        enabled = (state.dirty || state.cacheDirty) && !busy,
                        modifier = Modifier.testTag("mailtriage_settings_save_top"),
                    ) {
                        Text("Save")
                    }
                }
                Text(text = "Mail settings", style = MaterialTheme.typography.headlineSmall)
                if (state.profiles.size > 1) {
                    ProfileChips(
                        profiles = state.profiles,
                        selectedId = state.selectedId,
                        onSelect = onSelectProfile,
                    )
                }
            }
        }

        if (state.error != null && state.profiles.isNotEmpty()) {
            item(key = "inline_error") {
                Row(
                    modifier = Modifier.fillMaxWidth().testTag("mailtriage_settings_inline_error"),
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
        if (state.saved) {
            item(key = "saved") {
                Text(
                    text = MAIL_TRIAGE_SETTINGS_SAVED_MESSAGE,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.testTag("mailtriage_settings_saved"),
                )
            }
        }
        if (state.profileError != null) {
            item(key = "profile_error") {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(
                        text = state.profileError,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.testTag("mailtriage_settings_profile_error"),
                    )
                    if (state.conflict) {
                        TextButton(
                            onClick = onRetryProfile,
                            modifier = Modifier.testTag("mailtriage_settings_reload"),
                        ) {
                            Text("Reload")
                        }
                    }
                }
            }
        }

        item(key = "cache") {
            CacheWindowCard(
                state = state,
                onSelectCacheMonths = onSelectCacheMonths,
                onSaveCache = onSaveCache,
            )
        }

        item(key = "notifications") {
            MailNotificationsCard(
                mailNotifications = mailNotifications,
                onMailNotificationsChange = onMailNotificationsChange,
            )
        }

        item(key = "mailbox") {
            Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_settings_mailbox")) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text(text = "Mailbox", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                    Text(
                        text = form.mailbox.ifBlank { "No mailbox linked" },
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.testTag("mailtriage_settings_mailbox_text"),
                    )
                    Text(
                        text = "The mailbox and folder can only be chosen on the web.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    TextButton(
                        onClick = onChangeOnTheWeb,
                        modifier = Modifier.testTag("mailtriage_settings_change_on_web"),
                    ) {
                        Text("Change on the web")
                    }
                }
            }
        }

        item(key = "behaviour") {
            Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_settings_behaviour")) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(text = "Behaviour", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                    SwitchRow(
                        label = "Postmaster on",
                        checked = form.enabled,
                        onCheckedChange = { onEdit { f -> f.copy(enabled = it) } },
                        tag = "mailtriage_settings_enabled",
                    )
                    SwitchRow(
                        label = "Dry run (decide, but never mark read or alert)",
                        checked = form.dryRun,
                        onCheckedChange = { onEdit { f -> f.copy(dryRun = it) } },
                        tag = "mailtriage_settings_dry_run",
                    )
                    Text(
                        text = "Uncertain below",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    val low = MAIL_TRIAGE_THRESHOLD_STEPS.first()
                    val high = MAIL_TRIAGE_THRESHOLD_STEPS.last()
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Slider(
                            value = form.uncertainThreshold.toFloat(),
                            onValueChange = { raw ->
                                val snapped = MAIL_TRIAGE_THRESHOLD_STEPS.minBy { kotlin.math.abs(it - raw) }
                                onEdit { f -> f.copy(uncertainThreshold = snapped) }
                            },
                            valueRange = low.toFloat()..high.toFloat(),
                            steps = (MAIL_TRIAGE_THRESHOLD_STEPS.size - 2).coerceAtLeast(0),
                            modifier = Modifier.weight(1f).testTag("mailtriage_settings_threshold_slider"),
                        )
                        Text(
                            text = "${Math.round(form.uncertainThreshold * 100)}%",
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.testTag("mailtriage_settings_threshold_${thresholdTag(form.uncertainThreshold)}"),
                        )
                    }
                    Text(
                        text = "An unsure \"not important\" becomes an important alert below this confidence.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }

        item(key = "channels") {
            Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_settings_channels")) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(text = "Alerts", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                    Text(
                        text = "Channels for this mailbox. None chosen means your usual channels.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        val known = (MAIL_TRIAGE_CHANNELS + form.channels).distinct()
                        known.forEach { channel ->
                            FilterChip(
                                selected = channel in form.channels,
                                onClick = {
                                    onEdit { f ->
                                        val next = if (channel in f.channels) f.channels - channel else f.channels + channel
                                        f.copy(channels = next)
                                    }
                                },
                                label = { Text(channel) },
                                modifier = Modifier.testTag("mailtriage_settings_channel_$channel"),
                            )
                        }
                    }
                }
            }
        }

        item(key = "criteria") {
            Card(modifier = Modifier.fillMaxWidth().testTag("mailtriage_settings_criteria")) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Text(text = "What matters to me", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                    CriteriaField(
                        label = "Trusted senders (one per line)",
                        value = form.trustedSenders,
                        onChange = { value -> onEdit { f -> f.copy(trustedSenders = value) } },
                        onReset = { onEdit { f -> f.copy(trustedSenders = MailTriageCriteria.TRUSTED_SENDERS) } },
                        tag = "mailtriage_settings_trusted_senders",
                    )
                    CriteriaField(
                        label = "Important",
                        value = form.importantRules,
                        onChange = { value -> onEdit { f -> f.copy(importantRules = value) } },
                        onReset = { onEdit { f -> f.copy(importantRules = MailTriageCriteria.IMPORTANT_RULES) } },
                        tag = "mailtriage_settings_important_rules",
                    )
                    CriteriaField(
                        label = "Not important",
                        value = form.notImportantRules,
                        onChange = { value -> onEdit { f -> f.copy(notImportantRules = value) } },
                        onReset = { onEdit { f -> f.copy(notImportantRules = MailTriageCriteria.NOT_IMPORTANT_RULES) } },
                        tag = "mailtriage_settings_not_important_rules",
                    )
                    CriteriaField(
                        label = "Extra instructions",
                        value = form.extraInstructions,
                        onChange = { value -> onEdit { f -> f.copy(extraInstructions = value) } },
                        onReset = { onEdit { f -> f.copy(extraInstructions = MailTriageCriteria.EXTRA_INSTRUCTIONS) } },
                        tag = "mailtriage_settings_extra_instructions",
                    )
                    CriteriaField(
                        label = "Offers I'm interested in",
                        value = form.offerInterests,
                        onChange = { value -> onEdit { f -> f.copy(offerInterests = value) } },
                        onReset = { onEdit { f -> f.copy(offerInterests = MailTriageCriteria.OFFER_INTERESTS) } },
                        tag = "mailtriage_settings_offer_interests",
                    )
                }
            }
        }

        item(key = "save") {
            Button(
                onClick = onSave,
                enabled = (state.dirty || state.cacheDirty) && !busy,
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("mailtriage_settings_save"),
            ) {
                Text(if (state.saving) "Saving…" else "Save")
            }
        }
        if (form.rules.isNotEmpty()) {
            item(key = "rules_note") {
                Text(
                    text = "${form.rules.size} rule(s) are set on the web and are kept unchanged here.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

/** The person's phone notification switch for important mail from Postmaster. */
@Composable
private fun MailNotificationsCard(
    mailNotifications: Boolean,
    onMailNotificationsChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    Card(modifier = modifier.fillMaxWidth().testTag("mailtriage_notifications_section")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.Notifications,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(18.dp),
                )
                Text(
                    text = "Notifications",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
            }
            Text(
                text = "Send a phone notification when Postmaster flags an important mail.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = "Important mail notifications",
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.weight(1f),
                )
                Switch(
                    checked = mailNotifications,
                    onCheckedChange = onMailNotificationsChange,
                    modifier = Modifier.testTag("mail_notifications_toggle"),
                )
            }
        }
    }
}

/** The person's mail cache window: how much recent mail instant mailbox search filters. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CacheWindowCard(
    state: MailTriageSettingsUiState,
    onSelectCacheMonths: (Int) -> Unit,
    onSaveCache: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val busy = state.cacheSaving
    Card(modifier = modifier.fillMaxWidth().testTag("mailtriage_cache_section")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.Inventory,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(18.dp),
                )
                Text(
                    text = "Mail cache",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
            }
            Text(
                text =
                    "Mailbox search filters cached mail (without attachments) from this period " +
                        "instantly. Pressing Search in the mailbox queries the mail server.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                MAIL_CACHE_MONTH_CHOICES.forEach { months ->
                    FilterChip(
                        selected = state.cacheMonths == months,
                        onClick = { onSelectCacheMonths(months) },
                        enabled = !busy,
                        label = {
                            Text(
                                text =
                                    if (months == MAIL_CACHE_DEFAULT_MONTHS) {
                                        "$months months (default)"
                                    } else {
                                        "$months months"
                                    },
                            )
                        },
                        modifier = Modifier.testTag("mailtriage_cache_$months"),
                    )
                }
            }
            if (state.cacheWarning != null) {
                Text(
                    text = state.cacheWarning,
                    style = MaterialTheme.typography.bodySmall,
                    color = LocalBiflokColors.current.warn,
                    modifier = Modifier.testTag("mailtriage_cache_warning"),
                )
            }
            if (state.cacheError != null) {
                Text(
                    text = state.cacheError,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.testTag("mailtriage_cache_error"),
                )
            }
            if (state.cacheSaved) {
                Text(
                    text = "Cache window saved.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.testTag("mailtriage_cache_saved"),
                )
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Button(
                    onClick = onSaveCache,
                    enabled = state.cacheDirty && !busy,
                    modifier = Modifier.testTag("mailtriage_cache_save"),
                ) {
                    Text("Save cache window")
                }
                if (busy) {
                    Text(
                        text = "Saving…",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("mailtriage_cache_saving"),
                    )
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ProfileChips(
    profiles: List<ProfileDto>,
    selectedId: Long?,
    onSelect: (Long) -> Unit,
) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        profiles.forEach { profile ->
            FilterChip(
                selected = profile.id == selectedId,
                onClick = { onSelect(profile.id) },
                label = {
                    Text(
                        text = profile.name.ifBlank { "Mailbox ${profile.id}" },
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                },
                modifier = Modifier.testTag("mailtriage_settings_profile_${profile.id}"),
            )
        }
    }
}

@Composable
private fun SwitchRow(
    label: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    tag: String,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.weight(1f),
        )
        Switch(
            checked = checked,
            onCheckedChange = onCheckedChange,
            modifier = Modifier.testTag(tag),
        )
    }
}

@Composable
private fun CriteriaField(
    label: String,
    value: String,
    onChange: (String) -> Unit,
    onReset: () -> Unit,
    tag: String,
) {
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        OutlinedTextField(
            value = value,
            onValueChange = onChange,
            modifier = Modifier.fillMaxWidth().testTag(tag),
            label = { Text(label) },
            minLines = 3,
        )
        TextButton(onClick = onReset, modifier = Modifier.testTag("${tag}_reset")) {
            Text("Reset to defaults")
        }
    }
}

/** The test-tag-safe form of a threshold step: "080" for 0.80. */
fun thresholdTag(value: Double): String = String.format(Locale.US, "%03d", Math.round(value * 100))

@Preview(showBackground = true)
@Composable
private fun MailTriageSettingsScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MailTriageSettingsScreen(
            state =
                MailTriageSettingsUiState(
                    loading = false,
                    profiles = listOf(ProfileDto(id = 1, name = "Personal mail", version = 2)),
                    selectedId = 1,
                    form = MailTriageProfileForm(name = "Personal mail", mailbox = "me@example.org / INBOX"),
                    baseline = MailTriageProfileForm(name = "Personal mail", mailbox = "me@example.org / INBOX"),
                    cacheMonths = 12,
                    cacheBaseline = 12,
                ),
            onSelectProfile = {},
            onEdit = {},
            onRetry = {},
            onRetryProfile = {},
            onSave = {},
        )
    }
}
