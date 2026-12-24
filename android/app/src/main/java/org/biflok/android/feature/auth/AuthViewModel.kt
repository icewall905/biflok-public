package org.biflok.android.feature.auth

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.AppContainer
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.displayMessage
import org.biflok.android.core.settings.AppSettings

data class SignInUiState(
    val serverUrl: String = ApiClient.DEFAULT_SERVER_URL,
    val username: String = "",
    val password: String = "",
    val showPassword: Boolean = false,
    val submitting: Boolean = false,
    val error: String? = null,
    val signedIn: AuthUser? = null,
)

class AuthViewModel(
    private val repository: SessionRepository,
    private val settings: AppSettings,
) : ViewModel() {
    private val _uiState = MutableStateFlow(SignInUiState())
    val uiState: StateFlow<SignInUiState> = _uiState.asStateFlow()

    private val _restoring = MutableStateFlow(true)
    val restoring: StateFlow<Boolean> = _restoring.asStateFlow()

    private var serverUrlEdited = false
    private var usernameEdited = false
    private var restoreStarted = false

    /** Set by [signOut]: the session ending then is the person's own doing, not an expiry. */
    @Volatile
    private var signedOutByUser = false

    init {
        viewModelScope.launch {
            val url = settings.serverUrl.first()
            val username = settings.username.first()
            _uiState.update { state ->
                state.copy(
                    serverUrl = if (serverUrlEdited) state.serverUrl else url,
                    username = if (usernameEdited) state.username else username,
                )
            }
        }
        repository.observeSessionExpiry(viewModelScope)
        viewModelScope.launch {
            repository.state.collect { sessionState ->
                when (sessionState) {
                    is SessionState.SignedIn -> {
                        _uiState.update { state ->
                            // A sign-out on another thread may have overtaken this emission.
                            if (repository.state.value !is SessionState.SignedIn) return@update state
                            state.copy(
                                signedIn = sessionState.user,
                                password = "",
                                submitting = false,
                                error = null,
                            )
                        }
                    }
                    SessionState.SignedOut -> {
                        _uiState.update { state ->
                            if (state.signedIn != null && !signedOutByUser) {
                                state.copy(
                                    signedIn = null,
                                    password = "",
                                    submitting = false,
                                    error = "Sign in to continue.",
                                )
                            } else {
                                state.copy(signedIn = null)
                            }
                        }
                    }
                }
            }
        }
    }

    fun onServerUrlChange(value: String) {
        serverUrlEdited = true
        _uiState.update { it.copy(serverUrl = value, error = null) }
    }

    fun onUsernameChange(value: String) {
        usernameEdited = true
        _uiState.update { it.copy(username = value, error = null) }
    }

    fun onPasswordChange(value: String) {
        _uiState.update { it.copy(password = value, error = null) }
    }

    fun togglePasswordVisibility() {
        _uiState.update { it.copy(showPassword = !it.showPassword) }
    }

    fun signIn() {
        val current = _uiState.value
        if (current.submitting) return
        _uiState.update { it.copy(submitting = true, error = null) }
        signedOutByUser = false
        viewModelScope.launch {
            when (val result = repository.signIn(current.serverUrl, current.username, current.password)) {
                is SignInResult.Success -> {
                    _uiState.update { state ->
                        state.copy(
                            serverUrl = result.serverUrl,
                            username = result.user.username,
                            password = "",
                            submitting = false,
                            error = null,
                            signedIn = result.user,
                        )
                    }
                }
                is SignInResult.InvalidUrl -> {
                    _uiState.update { it.copy(submitting = false, error = result.message) }
                }
                is SignInResult.Failure -> {
                    _uiState.update {
                        it.copy(
                            submitting = false,
                            error = signInMessage(result.error),
                        )
                    }
                }
            }
        }
    }

    fun signOut() {
        signedOutByUser = true
        // The session is cleared first, so a signed-in update still in flight sees it gone.
        val snapshot = repository.clearSessionForSignOut()
        _uiState.update { it.copy(signedIn = null, password = "", error = null, submitting = false) }
        viewModelScope.launch {
            repository.finishSignOut(snapshot)
        }
    }

    /** Re-checks a persisted cookie once per process; the root owns the startup gate. */
    fun restoreSession() {
        if (restoreStarted) return
        restoreStarted = true
        viewModelScope.launch {
            try {
                repository.restoreSession()
                val session = repository.state.value
                if (session is SessionState.SignedIn) {
                    _uiState.update { state ->
                        state.copy(
                            signedIn = session.user,
                            password = "",
                            error = null,
                        )
                    }
                }
            } finally {
                _restoring.value = false
            }
        }
    }

    private fun signInMessage(error: ApiError): String =
        when (error) {
            ApiError.Unauthorized -> "Invalid username or password."
            else -> error.displayMessage
        }

    companion object {
        fun factory(container: AppContainer): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    AuthViewModel(container.sessionRepository, container.appSettings) as T
            }
    }
}
