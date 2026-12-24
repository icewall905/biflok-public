package org.biflok.android.feature.settings

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.biflok.android.core.nav.BottomTab
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import org.biflok.android.core.settings.AppSettings
import org.biflok.android.core.settings.NotificationToggles
import org.biflok.android.feature.auth.ServerUrlValidation
import org.biflok.android.feature.auth.ServerUrlValidator
import org.biflok.android.feature.auth.SessionState

data class SettingsUiState(
    // App settings (DataStore)
    val serverUrl: String = "",
    val serverUrlInput: String = "",
    val serverUrlError: String? = null,
    val serverUrlMessage: String? = null,
    val appLockEnabled: Boolean = true,
    val widgetDetails: Boolean = true,
    val notifications: NotificationToggles = NotificationToggles(),
    val pollIntervalMinutes: Int = AppSettings.DEFAULT_POLL_INTERVAL_MINUTES,
    val bottomTabs: List<BottomTab> = BottomTab.DEFAULT,
    // AppSettings has no theme API yet; the UI shows the system-following state read-only.
    val themeReadOnly: Boolean = true,
    // Account
    val accountLoading: Boolean = true,
    val profile: ProfileDto? = null,
    val profileError: String? = null,
    val displayNameDraft: String = "",
    val languageDraft: String = "",
    val profileSaving: Boolean = false,
    val profileSaveError: String? = null,
    val profileMessage: String? = null,
    val preferences: PreferencesDto? = null,
    val preferencesError: String? = null,
    val prefLanguageDraft: String = "",
    val prefUnitsDraft: String = "",
    val preferencesSaving: Boolean = false,
    val preferencesSaveError: String? = null,
    val preferencesMessage: String? = null,
    val assistant: AssistantDto? = null,
    val assistantError: String? = null,
    val assistantChoiceDraft: String = "",
    val assistantSaving: Boolean = false,
    val assistantSaveError: String? = null,
    val assistantMessage: String? = null,
    val channels: ChannelsDto? = null,
    val channelsError: String? = null,
    // Admin only
    val isAdmin: Boolean = false,
    val desktopLoading: Boolean = false,
    val desktop: DesktopSettings? = null,
    val desktopError: String? = null,
    val desktopRemoteEnabledDraft: Boolean = true,
    val desktopMaxStepsDraft: String = "25",
    val desktopConfirmPending: Boolean = false,
    val desktopSaving: Boolean = false,
    val desktopSaveError: String? = null,
    val desktopMessage: String? = null,
)

class SettingsViewModel(
    private val settings: AppSettings,
    private val repository: SettingsDataSource,
    private val sessionState: StateFlow<SessionState>,
) : ViewModel() {
    private val _uiState = MutableStateFlow(SettingsUiState())
    val uiState: StateFlow<SettingsUiState> = _uiState.asStateFlow()

    private var serverUrlEdited = false
    private var accountJob: kotlinx.coroutines.Job? = null
    private var desktopJob: kotlinx.coroutines.Job? = null
    private var desktopLoadedForAdmin = false

    init {
        viewModelScope.launch {
            settings.serverUrl.collect { url ->
                _uiState.update { state ->
                    state.copy(
                        serverUrl = url,
                        serverUrlInput = if (serverUrlEdited) state.serverUrlInput else url,
                    )
                }
            }
        }
        viewModelScope.launch {
            settings.appLockEnabled.collect { enabled ->
                _uiState.update { it.copy(appLockEnabled = enabled) }
            }
        }
        viewModelScope.launch {
            settings.widgetDetails.collect { show ->
                _uiState.update { it.copy(widgetDetails = show) }
            }
        }
        viewModelScope.launch {
            settings.pollIntervalMinutes.collect { minutes ->
                _uiState.update { it.copy(pollIntervalMinutes = minutes) }
            }
        }
        viewModelScope.launch {
            settings.notificationToggles.collect { toggles ->
                _uiState.update { it.copy(notifications = toggles) }
            }
        }
        viewModelScope.launch {
            settings.bottomTabs.collect { names ->
                _uiState.update { it.copy(bottomTabs = BottomTab.fromNames(names)) }
            }
        }
        viewModelScope.launch {
            sessionState.collect { session ->
                val admin = (session as? SessionState.SignedIn)?.user?.isAdmin == true
                if (!admin) desktopLoadedForAdmin = false
                _uiState.update { state ->
                    if (!admin) {
                        state.copy(
                            isAdmin = false,
                            desktopLoading = false,
                            desktop = null,
                            desktopError = null,
                            desktopConfirmPending = false,
                            desktopSaving = false,
                            desktopSaveError = null,
                            desktopMessage = null,
                        )
                    } else {
                        state.copy(isAdmin = true)
                    }
                }
                if (admin && !desktopLoadedForAdmin) {
                    desktopLoadedForAdmin = true
                    loadDesktop()
                }
            }
        }
        loadAccount()
    }

    // --- App settings (DataStore) ---

    fun onServerUrlChange(value: String) {
        serverUrlEdited = true
        _uiState.update {
            it.copy(serverUrlInput = value, serverUrlError = null, serverUrlMessage = null)
        }
    }

    fun saveServerUrl() {
        when (val result = ServerUrlValidator.validate(_uiState.value.serverUrlInput)) {
            is ServerUrlValidation.Invalid -> {
                _uiState.update {
                    it.copy(serverUrlError = result.message, serverUrlMessage = null)
                }
            }
            is ServerUrlValidation.Valid -> {
                _uiState.update {
                    it.copy(
                        serverUrlInput = result.normalized,
                        serverUrlError = null,
                        serverUrlMessage = "Server URL saved. Sign in again if you changed servers.",
                    )
                }
                viewModelScope.launch {
                    settings.setServerUrl(result.normalized)
                }
            }
        }
    }

    fun setAppLockEnabled(enabled: Boolean) {
        viewModelScope.launch {
            settings.setAppLockEnabled(enabled)
        }
    }

    fun setWidgetDetails(show: Boolean) {
        viewModelScope.launch {
            settings.setWidgetDetails(show)
        }
    }

    fun setNotificationToggles(toggles: NotificationToggles) {
        viewModelScope.launch {
            settings.setNotificationToggles(toggles)
        }
    }

    fun setBottomTabs(tabs: List<BottomTab>) {
        viewModelScope.launch {
            settings.setBottomTabs(tabs.map { it.name })
        }
    }

    fun setPollIntervalMinutes(minutes: Int) {
        if (minutes !in POLL_INTERVAL_OPTIONS) return
        viewModelScope.launch {
            settings.setPollIntervalMinutes(minutes)
        }
    }

    // --- Account ---

    fun retryAccount() {
        loadAccount()
    }

    private fun loadAccount() {
        if (accountJob?.isActive == true) return
        _uiState.update { it.copy(accountLoading = true) }
        accountJob =
            viewModelScope.launch {
                var profileError: String? = null
                var preferencesError: String? = null
                var assistantError: String? = null
                var channelsError: String? = null

                when (val profile = repository.loadProfile()) {
                    is Outcome.Ok -> {
                        _uiState.update {
                            it.copy(
                                profile = profile.value,
                                displayNameDraft = profile.value.displayName,
                                languageDraft = profile.value.language.orEmpty(),
                            )
                        }
                    }
                    is Outcome.Err -> profileError = profile.error.displayMessage
                }

                when (val preferences = repository.loadPreferences()) {
                    is Outcome.Ok -> {
                        _uiState.update {
                            it.copy(
                                preferences = preferences.value,
                                prefLanguageDraft = preferences.value.valueOf("language").orEmpty(),
                                prefUnitsDraft = preferences.value.valueOf("units").orEmpty(),
                            )
                        }
                    }
                    is Outcome.Err -> preferencesError = preferences.error.displayMessage
                }

                when (val assistant = repository.loadAssistant()) {
                    is Outcome.Ok -> {
                        _uiState.update {
                            it.copy(
                                assistant = assistant.value,
                                assistantChoiceDraft = assistant.value.choice,
                            )
                        }
                    }
                    is Outcome.Err -> assistantError = assistant.error.displayMessage
                }

                when (val channels = repository.loadChannels()) {
                    is Outcome.Ok -> {
                        _uiState.update { it.copy(channels = channels.value) }
                    }
                    is Outcome.Err -> channelsError = channels.error.displayMessage
                }

                _uiState.update {
                    it.copy(
                        accountLoading = false,
                        profileError = profileError,
                        profile = if (profileError != null) null else it.profile,
                        preferencesError = preferencesError,
                        preferences = if (preferencesError != null) null else it.preferences,
                        assistantError = assistantError,
                        assistant = if (assistantError != null) null else it.assistant,
                        channelsError = channelsError,
                        channels = if (channelsError != null) null else it.channels,
                    )
                }
            }
    }

    fun onDisplayNameChange(value: String) {
        _uiState.update {
            it.copy(displayNameDraft = value, profileSaveError = null, profileMessage = null)
        }
    }

    fun onLanguageChange(value: String) {
        _uiState.update {
            it.copy(languageDraft = value, profileSaveError = null, profileMessage = null)
        }
    }

    fun saveProfile() {
        val state = _uiState.value
        if (state.profileSaving) return
        val profile =
            state.profile ?: run {
                _uiState.update {
                    it.copy(profileSaveError = "Load your profile before saving.")
                }
                return
            }
        val displayName = state.displayNameDraft.trim()
        if (displayName.isEmpty()) {
            _uiState.update { it.copy(profileSaveError = "Give yourself a name.") }
            return
        }
        val updatedAt =
            profile.updatedAt?.takeIf { it.isNotBlank() } ?: run {
                _uiState.update { it.copy(profileSaveError = "Reload your profile before saving.") }
                return
            }
        val language = state.languageDraft.trim().ifEmpty { null }
        val request =
            ProfileUpdateRequest(
                displayName = displayName,
                kind = profile.kind,
                birthday = profile.birthday,
                language = language,
                timezone = profile.timezone,
                gender = profile.gender,
                enabled = profile.enabled,
                updatedAt = updatedAt,
            )
        _uiState.update {
            it.copy(profileSaving = true, profileSaveError = null, profileMessage = null)
        }
        viewModelScope.launch {
            when (val outcome = repository.saveProfile(request)) {
                is Outcome.Ok -> {
                    val saved = outcome.value
                    val savedAt = saved.updatedAt
                    _uiState.update {
                        it.copy(
                            profileSaving = false,
                            profile = saved,
                            preferences =
                                if (savedAt != null) {
                                    it.preferences?.copy(updatedAt = savedAt)
                                } else {
                                    it.preferences
                                },
                            displayNameDraft = saved.displayName,
                            languageDraft = saved.language.orEmpty(),
                            profileMessage = "Profile saved.",
                            profileSaveError = null,
                        )
                    }
                }
                is Outcome.Err -> {
                    val error = outcome.error
                    val reloaded = if (error is ApiError.Conflict) repository.loadProfile() else null
                    if (reloaded is Outcome.Ok) {
                        val fresh = reloaded.value
                        val freshAt = fresh.updatedAt
                        _uiState.update {
                            it.copy(
                                profileSaving = false,
                                profile = fresh,
                                preferences =
                                    if (freshAt != null) {
                                        it.preferences?.copy(updatedAt = freshAt)
                                    } else {
                                        it.preferences
                                    },
                                profileSaveError = error.displayMessage,
                            )
                        }
                    } else {
                        _uiState.update {
                            it.copy(
                                profileSaving = false,
                                profileSaveError = error.displayMessage,
                            )
                        }
                    }
                }
            }
        }
    }

    fun onPrefLanguageChange(value: String) {
        _uiState.update {
            it.copy(prefLanguageDraft = value, preferencesSaveError = null, preferencesMessage = null)
        }
    }

    fun onPrefUnitsChange(value: String) {
        _uiState.update {
            it.copy(prefUnitsDraft = value, preferencesSaveError = null, preferencesMessage = null)
        }
    }

    fun savePreferences() {
        val state = _uiState.value
        if (state.preferencesSaving) return
        val preferences =
            state.preferences ?: run {
                _uiState.update {
                    it.copy(preferencesSaveError = "Load your preferences before saving.")
                }
                return
            }
        val updatedAt =
            preferences.updatedAt?.takeIf { it.isNotBlank() } ?: run {
                _uiState.update {
                    it.copy(preferencesSaveError = "Reload your preferences before saving.")
                }
                return
            }
        val language = state.prefLanguageDraft.trim()
        val units = state.prefUnitsDraft.trim()
        val values =
            buildMap<String, kotlinx.serialization.json.JsonElement> {
                put("language", if (language.isEmpty()) JsonNull else JsonPrimitive(language))
                put("units", if (units.isEmpty()) JsonNull else JsonPrimitive(units))
            }.let(::JsonObject)
        _uiState.update {
            it.copy(preferencesSaving = true, preferencesSaveError = null, preferencesMessage = null)
        }
        viewModelScope.launch {
            when (val outcome = repository.savePreferences(PreferencesUpdateRequest(updatedAt, values))) {
                is Outcome.Ok -> {
                    val savedAt = outcome.value.updatedAt ?: updatedAt
                    _uiState.update {
                        val previous = it.preferences
                        it.copy(
                            preferencesSaving = false,
                            profile = it.profile?.copy(updatedAt = savedAt),
                            preferences =
                                previous?.copy(
                                    updatedAt = savedAt,
                                    preferences = updatedPreferences(previous, language, units),
                                ),
                            prefLanguageDraft = language,
                            prefUnitsDraft = units,
                            preferencesMessage = "Preferences saved.",
                            preferencesSaveError = null,
                        )
                    }
                }
                is Outcome.Err -> {
                    val error = outcome.error
                    val reloaded = if (error is ApiError.Conflict) repository.loadPreferences() else null
                    if (reloaded is Outcome.Ok) {
                        val fresh = reloaded.value
                        val freshAt = fresh.updatedAt
                        _uiState.update {
                            it.copy(
                                preferencesSaving = false,
                                preferences = fresh,
                                profile =
                                    if (freshAt != null) {
                                        it.profile?.copy(updatedAt = freshAt)
                                    } else {
                                        it.profile
                                    },
                                preferencesSaveError = error.displayMessage,
                            )
                        }
                    } else {
                        _uiState.update {
                            it.copy(
                                preferencesSaving = false,
                                preferencesSaveError = error.displayMessage,
                            )
                        }
                    }
                }
            }
        }
    }

    private fun updatedPreferences(
        current: PreferencesDto,
        language: String,
        units: String,
    ): List<PreferenceRowDto> {
        val rows = current.preferences.associateBy { it.key }.toMutableMap()
        rows["language"] =
            PreferenceRowDto(
                key = "language",
                value = if (language.isEmpty()) null else JsonPrimitive(language),
            )
        if (units.isNotEmpty()) {
            rows["units"] =
                PreferenceRowDto(
                    key = "units",
                    value = JsonPrimitive(units),
                )
        } else {
            rows.remove("units")
        }
        return rows.values.sortedBy { it.key }
    }

    fun onAssistantChoiceChange(choice: String) {
        _uiState.update {
            it.copy(assistantChoiceDraft = choice, assistantSaveError = null, assistantMessage = null)
        }
    }

    fun saveAssistant() {
        val state = _uiState.value
        if (state.assistantSaving) return
        val choice = state.assistantChoiceDraft.trim()
        if (choice.isEmpty()) {
            _uiState.update { it.copy(assistantSaveError = "Choose an assistant.") }
            return
        }
        _uiState.update {
            it.copy(assistantSaving = true, assistantSaveError = null, assistantMessage = null)
        }
        viewModelScope.launch {
            when (val outcome = repository.saveAssistantChoice(choice)) {
                is Outcome.Ok -> {
                    val saved = outcome.value.choice.ifBlank { choice }
                    _uiState.update {
                        it.copy(
                            assistantSaving = false,
                            assistant = it.assistant?.copy(choice = saved),
                            assistantChoiceDraft = saved,
                            assistantMessage = "Assistant updated.",
                            assistantSaveError = null,
                        )
                    }
                }
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(
                            assistantSaving = false,
                            assistantSaveError = outcome.error.displayMessage,
                        )
                    }
                }
            }
        }
    }

    // --- Admin: Desktop kill switch ---

    fun retryDesktop() {
        if (_uiState.value.isAdmin) loadDesktop()
    }

    private fun loadDesktop() {
        if (desktopJob?.isActive == true) return
        _uiState.update { it.copy(desktopLoading = true, desktopError = null) }
        desktopJob =
            viewModelScope.launch {
                when (val outcome = repository.loadDesktopSettings(isAdmin = true)) {
                    is Outcome.Ok -> {
                        val desktop = outcome.value
                        _uiState.update {
                            it.copy(
                                desktopLoading = false,
                                desktop = desktop,
                                desktopRemoteEnabledDraft = desktop.remoteEnabled ?: false,
                                desktopMaxStepsDraft = desktop.maxSteps.toString(),
                                desktopError = null,
                            )
                        }
                    }
                    is Outcome.Err -> {
                        _uiState.update {
                            it.copy(
                                desktopLoading = false,
                                desktop = null,
                                desktopError = outcome.error.displayMessage,
                            )
                        }
                    }
                }
            }
    }

    fun onDesktopRemoteEnabledChange(enabled: Boolean) {
        _uiState.update {
            it.copy(
                desktopRemoteEnabledDraft = enabled,
                desktopSaveError = null,
                desktopMessage = null,
            )
        }
    }

    fun onDesktopMaxStepsChange(value: String) {
        _uiState.update {
            it.copy(
                desktopMaxStepsDraft = value.filter { ch -> ch.isDigit() }.take(2),
                desktopSaveError = null,
                desktopMessage = null,
            )
        }
    }

    fun requestDesktopSave() {
        val state = _uiState.value
        if (!state.isAdmin || state.desktopSaving) return
        val desktop = state.desktop ?: return
        val maxSteps = state.desktopMaxStepsDraft.toIntOrNull()
        if (maxSteps == null ||
            maxSteps !in DesktopSettings.MIN_STEPS..DesktopSettings.MAX_STEPS
        ) {
            _uiState.update {
                it.copy(
                    desktopSaveError =
                        "Max steps must be between ${DesktopSettings.MIN_STEPS} and " +
                            "${DesktopSettings.MAX_STEPS}.",
                    desktopMessage = null,
                )
            }
            return
        }
        val remoteChanged =
            desktop.supportsRemoteSwitch &&
                state.desktopRemoteEnabledDraft != (desktop.remoteEnabled ?: true)
        val stepsChanged = maxSteps != desktop.maxSteps
        if (!remoteChanged && !stepsChanged) {
            _uiState.update {
                it.copy(desktopMessage = "No changes to save.", desktopSaveError = null)
            }
            return
        }
        _uiState.update {
            it.copy(
                desktopConfirmPending = true,
                desktopSaveError = null,
                desktopMessage = null,
            )
        }
    }

    fun cancelDesktopSave() {
        _uiState.update { it.copy(desktopConfirmPending = false) }
    }

    fun confirmDesktopSave() {
        val state = _uiState.value
        if (!state.isAdmin || state.desktopSaving) return
        val desktop = state.desktop ?: return
        val maxSteps = state.desktopMaxStepsDraft.toIntOrNull() ?: return
        val remoteEnabled =
            if (desktop.supportsRemoteSwitch) state.desktopRemoteEnabledDraft else null
        _uiState.update {
            it.copy(
                desktopConfirmPending = false,
                desktopSaving = true,
                desktopSaveError = null,
                desktopMessage = null,
            )
        }
        viewModelScope.launch {
            val outcome =
                repository.saveDesktopSettings(
                    current = desktop,
                    remoteEnabled = remoteEnabled,
                    maxSteps = maxSteps,
                    isAdmin = true,
                )
            when (outcome) {
                is Outcome.Ok -> {
                    val saved = outcome.value
                    _uiState.update {
                        it.copy(
                            desktopSaving = false,
                            desktop = saved,
                            desktopRemoteEnabledDraft = saved.remoteEnabled ?: false,
                            desktopMaxStepsDraft = saved.maxSteps.toString(),
                            desktopMessage = "Desktop settings saved.",
                            desktopSaveError = null,
                        )
                    }
                }
                is Outcome.Err -> {
                    _uiState.update {
                        it.copy(
                            desktopSaving = false,
                            desktopSaveError = outcome.error.displayMessage,
                        )
                    }
                }
            }
        }
    }

    companion object {
        val POLL_INTERVAL_OPTIONS: List<Int> = listOf(15, 30, 60)

        fun factory(
            settings: AppSettings,
            repository: SettingsDataSource,
            sessionState: StateFlow<SessionState>,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = SettingsViewModel(settings, repository, sessionState) as T
            }
    }
}
