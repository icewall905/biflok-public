package org.biflok.android.feature.mailtriage

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

const val MAIL_TRIAGE_SETTINGS_CONFLICT_MESSAGE =
    "This mailbox's settings changed elsewhere since you opened this page. Reload to get the latest, then edit again."

const val MAIL_TRIAGE_SETTINGS_SAVED_MESSAGE = "Settings saved."

/**
 * One profile in the Android form. The server stores each string field as nullable; the form
 * edits it as "" so a field can be cleared. [rules] and the behaviour fields the form does not
 * show are kept for the server: a PUT only sends what changed.
 */
data class MailTriageProfileForm(
    val name: String = "",
    val folder: String = "INBOX",
    val enabled: Boolean = true,
    val dryRun: Boolean = true,
    val trustedSenders: String = "",
    val importantRules: String = "",
    val notImportantRules: String = "",
    val extraInstructions: String = "",
    val offerInterests: String = "",
    val uncertainThreshold: Double = 0.8,
    val channels: List<String> = emptyList(),
    /** Read-only on Android in v1 (07 §7.5); shown with "Change on the web". */
    val mailbox: String = "",
    val rules: List<MailTriageRuleDto> = emptyList(),
    val version: Int = 1,
) {
    companion object {
        fun of(profile: ProfileDto): MailTriageProfileForm {
            val account = profile.account
            val mailbox =
                when {
                    account == null -> ""
                    !account.username.isNullOrBlank() && !account.host.isNullOrBlank() -> "${account.username}@${account.host}"
                    !account.label.isBlank() -> account.label
                    else -> account.username ?: account.host.orEmpty()
                }
            return MailTriageProfileForm(
                name = profile.name,
                folder = profile.folder,
                enabled = profile.enabled,
                dryRun = profile.dryRun,
                trustedSenders = profile.trustedSenders,
                importantRules = profile.importantRules,
                notImportantRules = profile.notImportantRules,
                extraInstructions = profile.extraInstructions,
                offerInterests = profile.offerInterests,
                uncertainThreshold = profile.uncertainThreshold,
                channels = profile.channels,
                mailbox = if (mailbox.isBlank()) "" else "$mailbox / ${profile.folder}",
                rules = profile.rules,
                version = profile.version,
            )
        }
    }
}

/** The editable channels of the person (03 §3.6); a free-text entry keeps a channel name the app does not list. */
val MAIL_TRIAGE_CHANNELS = listOf("matrix", "ntfy", "gotify", "speaker")

/** The cache-window choices of `GET`/`PUT mail/cache` (3, 6, 12 default or 24 months). */
val MAIL_CACHE_MONTH_CHOICES = listOf(3, 6, 12, 24)

const val MAIL_CACHE_DEFAULT_MONTHS = 12

/** The threshold bounds of 02/05 §5.1. */
const val MAIL_TRIAGE_THRESHOLD_MIN = 0.5
const val MAIL_TRIAGE_THRESHOLD_MAX = 0.95

/** Threshold choices, 0.05 apart, so the spec's 0.5–0.95 range is usable on a phone without a slider. */
val MAIL_TRIAGE_THRESHOLD_STEPS: List<Double> =
    generateSequence(MAIL_TRIAGE_THRESHOLD_MIN) { it + 0.05 }.takeWhile { it <= MAIL_TRIAGE_THRESHOLD_MAX + 1e-9 }.toList()

data class MailTriageSettingsUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val profiles: List<ProfileDto> = emptyList(),
    val selectedId: Long? = null,
    val form: MailTriageProfileForm? = null,
    /** The form as it was loaded (or last saved); equal to [form] when nothing changed. */
    val baseline: MailTriageProfileForm? = null,
    val loadingProfile: Boolean = false,
    val saving: Boolean = false,
    val error: String? = null,
    val profileError: String? = null,
    val forbidden: Boolean = false,
    val conflict: Boolean = false,
    val saved: Boolean = false,
    /** The cache window in months; [MAIL_CACHE_DEFAULT_MONTHS] until `GET mail/cache` answers. */
    val cacheMonths: Int = MAIL_CACHE_DEFAULT_MONTHS,
    /** The saved cache window the form loaded or last saved; equal to [cacheMonths] when unchanged. */
    val cacheBaseline: Int = MAIL_CACHE_DEFAULT_MONTHS,
    val cacheSaving: Boolean = false,
    val cacheSaved: Boolean = false,
    val cacheError: String? = null,
    /** Non-blocking warning when `GET mail/cache` failed and the default is shown. */
    val cacheWarning: String? = null,
) {
    val dirty: Boolean get() = form != null && form != baseline

    val cacheDirty: Boolean get() = cacheMonths != cacheBaseline

    /** A save sends only overridden fields; `null` when the form cannot be sent. */
    fun updatePayload(): ProfileUpdateRequest? {
        val form = form ?: return null
        val baseline = baseline ?: return null
        if (form == baseline) return null
        return ProfileUpdateRequest(
            version = baseline.version,
            name = form.name.trim().takeIf { it != baseline.name },
            enabled = form.enabled.takeIf { it != baseline.enabled },
            dryRun = form.dryRun.takeIf { it != baseline.dryRun },
            trustedSenders = form.trustedSenders.takeIf { it != baseline.trustedSenders },
            importantRules = form.importantRules.takeIf { it != baseline.importantRules },
            notImportantRules = form.notImportantRules.takeIf { it != baseline.notImportantRules },
            extraInstructions = form.extraInstructions.takeIf { it != baseline.extraInstructions },
            offerInterests = form.offerInterests.takeIf { it != baseline.offerInterests },
            uncertainThreshold = form.uncertainThreshold.takeIf { it != baseline.uncertainThreshold },
            channels = form.channels.takeIf { it != baseline.channels },
        )
    }
}

class MailTriageSettingsViewModel(
    private val repository: MailTriageRepository,
    /** The profile the overview opened; the first visible one is shown when null. */
    private val initialProfileId: Long? = null,
) : ViewModel() {
    private val _uiState = MutableStateFlow(MailTriageSettingsUiState())
    val uiState: StateFlow<MailTriageSettingsUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null
    private var profileJob: Job? = null
    private var saveJob: Job? = null
    private var cacheSaveJob: Job? = null

    init {
        load()
    }

    fun refresh() {
        load(force = true)
    }

    fun retry() {
        load(force = true)
    }

    fun retryProfile() {
        val id = _uiState.value.selectedId ?: return
        loadProfile(id, force = true)
    }

    fun selectProfile(id: Long) {
        if (id == _uiState.value.selectedId && _uiState.value.form != null) return
        loadProfile(id)
    }

    fun edit(transform: (MailTriageProfileForm) -> MailTriageProfileForm) {
        _uiState.update { state ->
            val form = state.form ?: return@update state
            state.copy(form = transform(form), saved = false, conflict = false)
        }
    }

    fun setEnabled(enabled: Boolean) = edit { it.copy(enabled = enabled) }

    fun setDryRun(dryRun: Boolean) = edit { it.copy(dryRun = dryRun) }

    fun setThreshold(value: Double) =
        edit {
            it.copy(uncertainThreshold = value.coerceIn(MAIL_TRIAGE_THRESHOLD_MIN, MAIL_TRIAGE_THRESHOLD_MAX))
        }

    fun toggleChannel(channel: String) =
        edit { form ->
            val next = if (channel in form.channels) form.channels - channel else form.channels + channel
            form.copy(channels = next)
        }

    fun resetImportantRules() = edit { it.copy(importantRules = MailTriageCriteria.IMPORTANT_RULES) }

    fun resetNotImportantRules() = edit { it.copy(notImportantRules = MailTriageCriteria.NOT_IMPORTANT_RULES) }

    fun resetTrustedSenders() = edit { it.copy(trustedSenders = MailTriageCriteria.TRUSTED_SENDERS) }

    fun resetExtraInstructions() = edit { it.copy(extraInstructions = MailTriageCriteria.EXTRA_INSTRUCTIONS) }

    fun resetOfferInterests() = edit { it.copy(offerInterests = MailTriageCriteria.OFFER_INTERESTS) }

    /** Selects a cache window; invalid choices are ignored and the server validates too. */
    fun setCacheMonths(months: Int) {
        if (months !in MAIL_CACHE_MONTH_CHOICES) return
        if (_uiState.value.cacheSaving) return
        _uiState.update { it.copy(cacheMonths = months, cacheSaved = false, cacheError = null) }
    }

    /** `PUT mail/cache {months}`: saves the cache window and prunes older cached mail. */
    fun saveCache() {
        val state = _uiState.value
        val months = state.cacheMonths
        if (months !in MAIL_CACHE_MONTH_CHOICES) return
        if (months == state.cacheBaseline) return
        if (cacheSaveJob?.isActive == true) return
        _uiState.update { it.copy(cacheSaving = true, cacheSaved = false, cacheError = null) }
        cacheSaveJob =
            viewModelScope.launch {
                when (val outcome = repository.updateMailCache(months)) {
                    is Outcome.Ok -> {
                        val saved =
                            outcome.value.months.takeIf { it in MAIL_CACHE_MONTH_CHOICES } ?: months
                        _uiState.update {
                            it.copy(
                                cacheSaving = false,
                                cacheMonths = saved,
                                cacheBaseline = saved,
                                cacheSaved = true,
                                cacheError = null,
                                cacheWarning = null,
                            )
                        }
                    }
                    is Outcome.Err -> {
                        _uiState.update {
                            it.copy(
                                cacheSaving = false,
                                cacheSaved = false,
                                cacheError = mailTriageSettingsErrorText(outcome.error),
                            )
                        }
                    }
                }
            }
    }

    /**
     * PUTs the changed fields under the loaded version; a 409 asks the person to reload. A
     * changed cache window is saved through [saveCache] too, so the single Save action covers
     * both the profile form and the person-level cache preference.
     */
    fun save() {
        val state = _uiState.value
        if (state.cacheDirty) saveCache()
        val id = state.selectedId ?: return
        val payload = state.updatePayload() ?: return
        if (saveJob?.isActive == true) return
        _uiState.update { it.copy(saving = true, profileError = null, conflict = false, saved = false) }
        saveJob =
            viewModelScope.launch {
                when (val outcome = repository.updateProfile(id, payload)) {
                    is Outcome.Ok -> {
                        val form = MailTriageProfileForm.of(outcome.value)
                        _uiState.update { current ->
                            current.copy(
                                saving = false,
                                profileError = null,
                                conflict = false,
                                saved = true,
                                form = form,
                                baseline = form,
                            )
                        }
                    }
                    is Outcome.Err -> {
                        val error = outcome.error
                        if (error is ApiError.Conflict) {
                            // A stale version: keep the edits so they can be copied, but say what to do.
                            _uiState.update {
                                it.copy(
                                    saving = false,
                                    conflict = true,
                                    saved = false,
                                    profileError = MAIL_TRIAGE_SETTINGS_CONFLICT_MESSAGE,
                                )
                            }
                        } else {
                            _uiState.update {
                                it.copy(saving = false, saved = false, profileError = mailTriageSettingsErrorText(error))
                            }
                        }
                    }
                }
            }
    }

    private fun load(force: Boolean = false) {
        if (loadJob?.isActive == true && !force) return
        loadJob?.cancel()
        val hasProfiles = _uiState.value.profiles.isNotEmpty()
        _uiState.update {
            if (hasProfiles) {
                it.copy(refreshing = true, error = null)
            } else {
                it.copy(loading = true, refreshing = false, error = null, forbidden = false)
            }
        }
        loadJob =
            viewModelScope.launch {
                // The cache window is a person-level preference independent of profiles; a
                // failure keeps the default 12 and shows a non-blocking warning.
                when (val cacheOutcome = repository.mailCache()) {
                    is Outcome.Ok -> {
                        val months =
                            cacheOutcome.value.months.takeIf { it in MAIL_CACHE_MONTH_CHOICES }
                                ?: MAIL_CACHE_DEFAULT_MONTHS
                        _uiState.update {
                            it.copy(
                                cacheMonths = months,
                                cacheBaseline = months,
                                cacheWarning = null,
                                cacheError = null,
                                cacheSaved = false,
                            )
                        }
                    }
                    is Outcome.Err -> {
                        val reason = mailTriageSettingsErrorText(cacheOutcome.error)
                        _uiState.update {
                            it.copy(
                                cacheMonths = MAIL_CACHE_DEFAULT_MONTHS,
                                cacheBaseline = MAIL_CACHE_DEFAULT_MONTHS,
                                cacheWarning =
                                    "Could not load the mail cache window ($reason). " +
                                        "Showing the default of $MAIL_CACHE_DEFAULT_MONTHS months.",
                            )
                        }
                    }
                }
                when (val outcome = repository.profiles()) {
                    is Outcome.Ok -> {
                        val profiles = outcome.value
                        _uiState.update { it.copy(loading = false, refreshing = false, error = null, profiles = profiles) }
                        val wanted =
                            _uiState.value.selectedId?.takeIf { id -> profiles.any { it.id == id } }
                                ?: initialProfileId?.takeIf { id -> profiles.any { it.id == id } }
                                ?: profiles.firstOrNull()?.id
                        if (wanted != null) {
                            loadProfile(wanted, force = true)
                        } else {
                            _uiState.update { it.copy(form = null, baseline = null, selectedId = null) }
                        }
                    }
                    is Outcome.Err -> {
                        val error = outcome.error
                        val message = mailTriageErrorText(error)
                        _uiState.update { current ->
                            current.copy(
                                loading = false,
                                refreshing = false,
                                error = message,
                                forbidden = error is ApiError.Forbidden,
                            )
                        }
                    }
                }
            }
    }

    private fun loadProfile(
        id: Long,
        force: Boolean = false,
    ) {
        if (profileJob?.isActive == true && !force) return
        profileJob?.cancel()
        _uiState.update {
            it.copy(
                selectedId = id,
                loadingProfile = true,
                profileError = null,
                conflict = false,
                saved = false,
                form = null,
                baseline = null,
            )
        }
        profileJob =
            viewModelScope.launch {
                when (val outcome = repository.profile(id)) {
                    is Outcome.Ok -> {
                        val form = MailTriageProfileForm.of(outcome.value)
                        _uiState.update { current ->
                            if (current.selectedId != id) {
                                current
                            } else {
                                current.copy(
                                    loadingProfile = false,
                                    profileError = null,
                                    form = form,
                                    baseline = form,
                                )
                            }
                        }
                    }
                    is Outcome.Err -> {
                        _uiState.update { current ->
                            if (current.selectedId != id) {
                                current
                            } else {
                                current.copy(
                                    loadingProfile = false,
                                    profileError = mailTriageSettingsErrorText(outcome.error),
                                )
                            }
                        }
                    }
                }
            }
    }

    companion object {
        fun factory(
            repository: MailTriageRepository,
            initialProfileId: Long? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    MailTriageSettingsViewModel(repository, initialProfileId) as T
            }
    }
}

/**
 * A settings load or save that failed. A profile's own settings are theirs (06 §6.5), so a
 * missing profile says so rather than "not found".
 */
fun mailTriageSettingsErrorText(error: ApiError): String =
    when (error) {
        is ApiError.NotFound -> "This mailbox is not available."
        is ApiError.Conflict -> MAIL_TRIAGE_SETTINGS_CONFLICT_MESSAGE
        is ApiError.Offline -> mailTriageErrorText(error)
        is ApiError.Forbidden -> mailTriageErrorText(error)
        else -> error.displayMessage
    }
