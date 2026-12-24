package org.biflok.android.feature.settings

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

data class AboutUiState(
    val loading: Boolean = true,
    val isAdmin: Boolean = false,
    val session: SessionInfoDto? = null,
    val sessionError: String? = null,
    val about: AboutDto? = null,
    val aboutError: String? = null,
) {
    val serverRelease: String? get() = about?.release?.takeIf { it.isNotBlank() }
}

/** Loads `/session` for everyone and `/settings/about` only for administrators. */
class AboutViewModel(
    private val repository: SettingsDataSource,
    private val isAdmin: Boolean,
) : ViewModel() {
    private val _uiState = MutableStateFlow(AboutUiState(isAdmin = isAdmin))
    val uiState: StateFlow<AboutUiState> = _uiState.asStateFlow()

    init {
        load()
    }

    fun retry() {
        load()
    }

    private fun load() {
        _uiState.update { it.copy(loading = true) }
        viewModelScope.launch {
            var sessionError: String? = null
            when (val session = repository.loadSession()) {
                is Outcome.Ok -> {
                    _uiState.update {
                        it.copy(session = session.value, sessionError = null)
                    }
                }
                is Outcome.Err -> sessionError = session.error.displayMessage
            }
            var aboutError: String? = null
            if (isAdmin) {
                when (val about = repository.loadAbout(isAdmin = true)) {
                    is Outcome.Ok -> {
                        _uiState.update {
                            it.copy(about = about.value, aboutError = null)
                        }
                    }
                    is Outcome.Err -> aboutError = about.error.displayMessage
                }
            }
            _uiState.update {
                it.copy(
                    loading = false,
                    sessionError = sessionError,
                    about = if (aboutError != null) null else it.about,
                    aboutError = aboutError,
                )
            }
        }
    }

    companion object {
        fun factory(
            repository: SettingsDataSource,
            isAdmin: Boolean,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = AboutViewModel(repository, isAdmin) as T
            }
    }
}
