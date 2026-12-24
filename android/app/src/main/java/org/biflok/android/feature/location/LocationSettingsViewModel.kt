package org.biflok.android.feature.location

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import org.biflok.android.core.settings.LocationPreferences

data class LocationSettingsUiState(
    val loading: Boolean = true,
    val error: String? = null,
    val server: LocationStateDto? = null,
    /** This phone's switch: whether it reports at all. */
    val localSharing: Boolean = false,
    val intervalMinutes: Int = LocationIntervals.DEFAULT_MINUTES,
    val saving: Boolean = false,
    val actionError: String? = null,
    /** The person said no to the location permission the last time it was asked. */
    val permissionDenied: Boolean = false,
) {
    val settings: LocationSettingsDto get() = server?.settings ?: LocationSettingsDto()

    /** On only when both this phone and the account have it on. */
    val sharing: Boolean get() = localSharing && settings.sharing
}

class LocationSettingsViewModel(
    private val repository: LocationDataSource,
    private val preferences: LocationPreferences,
    private val service: LocationServiceControl,
) : ViewModel() {
    private val _uiState = MutableStateFlow(LocationSettingsUiState())
    val uiState: StateFlow<LocationSettingsUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null
    private var saveJob: Job? = null

    /** The last sharing choice not yet confirmed by the server; null when settled. */
    private var desiredSharing: Boolean? = null

    init {
        // A switch left on for another account is cleared before anything shows it.
        viewModelScope.launch { preferences.sharingAllowedForCurrentAccount() }
        viewModelScope.launch {
            preferences.locationSharing.collect { on -> _uiState.update { it.copy(localSharing = on) } }
        }
        viewModelScope.launch {
            preferences.locationIntervalMinutes.collect { minutes ->
                _uiState.update { it.copy(intervalMinutes = LocationIntervals.normalize(minutes)) }
            }
        }
        refresh()
    }

    fun refresh() {
        if (loadJob?.isActive == true) return
        _uiState.update { it.copy(loading = it.server == null, error = null) }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.load()) {
                    is Outcome.Ok -> {
                        _uiState.update { it.copy(loading = false, server = outcome.value, error = null) }
                        // Turned off elsewhere (the console, or the server after a 409): stop here too.
                        if (!outcome.value.settings.sharing && _uiState.value.localSharing) {
                            preferences.setLocationSharing(false)
                            service.stop()
                        }
                    }
                    is Outcome.Err -> _uiState.update { it.copy(loading = false, error = outcome.error.displayMessage) }
                }
            }
    }

    /** Call with the permission result before turning sharing on; off needs no permission. */
    fun onPermissionResult(granted: Boolean) {
        _uiState.update { it.copy(permissionDenied = !granted) }
        if (granted) setSharing(true)
    }

    fun setSharing(on: Boolean) {
        if (_uiState.value.server == null) {
            _uiState.update { it.copy(actionError = "Location settings have not loaded yet.") }
            return
        }
        // The latest choice wins: a save already in flight settles to it when it finishes.
        desiredSharing = on
        if (!on) {
            // Stop reporting at once, whatever the server says; the server then deletes the point.
            viewModelScope.launch {
                preferences.setLocationSharing(false)
                service.stop()
            }
        }
        if (saveJob?.isActive == true) return
        _uiState.update { it.copy(actionError = null) }
        saveJob = viewModelScope.launch { settleSharing() }
    }

    /**
     * Saves sharing until the server matches the last choice, then starts the phone only if that
     * choice is still "on": turning it off while an "on" save is in flight never restarts it.
     */
    private suspend fun settleSharing() {
        var attempts = 0
        while (true) {
            val want = desiredSharing ?: return
            if (_uiState.value.settings.sharing == want) {
                desiredSharing = null
                if (want) startForCurrentAccount()
                return
            }
            if (attempts >= MAX_SHARING_SAVES) {
                // The server keeps answering with the other value; stop asking.
                desiredSharing = null
                _uiState.update { it.copy(actionError = "Biflok did not take the change. Try again.") }
                return
            }
            attempts++
            if (!runSave { it.copy(sharing = want) }) {
                desiredSharing = null
                return
            }
        }
    }

    private suspend fun startForCurrentAccount() {
        val account = preferences.username.first().trim()
        if (account.isEmpty()) {
            _uiState.update { it.copy(actionError = "Sign in again to share your location.") }
            return
        }
        preferences.setLocationSharing(true, owner = account)
        service.start()
    }

    fun setShareAssistant(on: Boolean) = save({ it.copy(shareAssistant = on) })

    fun setShareHa(on: Boolean) = save({ it.copy(shareHa = on) })

    fun toggleViewer(key: String) =
        save({ settings ->
            val viewers = if (key in settings.viewers) settings.viewers - key else settings.viewers + key
            settings.copy(viewers = viewers)
        })

    fun setIntervalMinutes(minutes: Int) {
        val normalized = LocationIntervals.normalize(minutes)
        _uiState.update { it.copy(intervalMinutes = normalized) }
        viewModelScope.launch { preferences.setLocationIntervalMinutes(normalized) }
    }

    /** Tests: waits for the load and save in flight, so none outlives the test's main dispatcher. */
    internal suspend fun awaitIdle() {
        loadJob?.join()
        saveJob?.join()
    }

    fun clearActionError() {
        _uiState.update { it.copy(actionError = null) }
    }

    private fun save(change: (LocationSettingsDto) -> LocationSettingsDto) {
        if (saveJob?.isActive == true) return
        if (_uiState.value.server == null) {
            _uiState.update { it.copy(actionError = "Location settings have not loaded yet.") }
            return
        }
        _uiState.update { it.copy(actionError = null) }
        saveJob =
            viewModelScope.launch {
                if (runSave(change)) settleSharing()
            }
    }

    /** One PUT of the current settings with [change] applied; true when the server took it. */
    private suspend fun runSave(change: (LocationSettingsDto) -> LocationSettingsDto): Boolean {
        val next = change(_uiState.value.settings)
        _uiState.update { it.copy(saving = true) }
        return when (val outcome = repository.saveSettings(next)) {
            is Outcome.Ok -> {
                _uiState.update { it.copy(saving = false, server = outcome.value) }
                true
            }
            is Outcome.Err -> {
                _uiState.update { it.copy(saving = false, actionError = outcome.error.displayMessage) }
                false
            }
        }
    }

    companion object {
        private const val MAX_SHARING_SAVES = 3

        fun factory(
            repository: LocationDataSource,
            preferences: LocationPreferences,
            service: LocationServiceControl,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    LocationSettingsViewModel(repository, preferences, service) as T
            }
    }
}
