package org.biflok.android.feature.auth

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.SessionCookieJar
import org.biflok.android.core.settings.AppSettings

/**
 * Owns the console session: login/logout, role from `/session`, and local session expiry.
 * It never stores the password and keeps the server URL and username for prefill.
 */
class SessionRepository(
    private val settings: AppSettings,
    private val cookieJar: SessionCookieJar,
    private val apiClientFor: (String) -> ApiClient,
    private val sessionExpired: SharedFlow<Unit>,
    private val onSessionCleared: () -> Unit = {},
    private val logoutTimeoutMillis: Long = DEFAULT_LOGOUT_TIMEOUT_MILLIS,
) {
    private val _state = MutableStateFlow<SessionState>(SessionState.SignedOut)
    val state: StateFlow<SessionState> = _state.asStateFlow()

    @Volatile
    private var activeServerUrl: String? = null

    suspend fun signIn(
        rawServerUrl: String,
        username: String,
        password: String,
    ): SignInResult {
        val serverUrl =
            when (val validation = ServerUrlValidator.validate(rawServerUrl)) {
                is ServerUrlValidation.Invalid -> return SignInResult.InvalidUrl(validation.message)
                is ServerUrlValidation.Valid -> validation.normalized
            }
        val trimmedUsername = username.trim()
        settings.setServerUrl(serverUrl)
        settings.setUsername(trimmedUsername)

        val api = apiClientFor(serverUrl)
        val authApi = api.create(AuthApi::class.java)
        activeServerUrl = serverUrl
        return try {
            val login =
                when (val outcome = api.outcome { authApi.login(LoginRequest(trimmedUsername, password)) }) {
                    is Outcome.Err -> {
                        clearLocalSession()
                        return SignInResult.Failure(outcome.error)
                    }
                    is Outcome.Ok -> outcome.value
                }

            when (val outcome = api.outcome { authApi.session() }) {
                is Outcome.Err -> {
                    // login may have stored a cookie; never keep it when the session check did not succeed.
                    clearLocalSession()
                    SignInResult.Failure(outcome.error)
                }
                is Outcome.Ok -> {
                    val dto = outcome.value
                    val user =
                        AuthUser(
                            username =
                                dto.username?.trim()?.takeIf { it.isNotEmpty() }
                                    ?: login.username?.trim()?.takeIf { it.isNotEmpty() }
                                    ?: trimmedUsername,
                            role = normalizeRole(dto.role?.takeIf { !it.isNullOrBlank() } ?: login.role),
                        )
                    settings.setUsername(user.username)
                    _state.value = SessionState.SignedIn(user)
                    SignInResult.Success(user, serverUrl)
                }
            }
        } catch (error: CancellationException) {
            // login may have stored a cookie before the caller was cancelled; never keep it unverified.
            clearLocalSession()
            throw error
        } catch (error: Exception) {
            clearLocalSession()
            SignInResult.Failure(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
        }
    }

    /** Re-checks a persisted cookie on startup; never calls the server when no cookie is stored. */
    suspend fun restoreSession(): Outcome<AuthUser> {
        val serverUrl = settings.serverUrl.first()
        activeServerUrl = serverUrl
        val savedUsername = settings.username.first()
        val api =
            try {
                apiClientFor(serverUrl)
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                _state.value = SessionState.SignedOut
                return Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
            }
        if (cookieJar.loadForRequest(api.apiBaseUrl).isEmpty()) {
            _state.value = SessionState.SignedOut
            return Outcome.Err(ApiError.Unauthorized)
        }
        val authApi = api.create(AuthApi::class.java)
        return when (val outcome = api.outcome { authApi.session() }) {
            is Outcome.Ok -> {
                val dto = outcome.value
                val user =
                    AuthUser(
                        username =
                            dto.username?.trim()?.takeIf { it.isNotEmpty() }
                                ?: savedUsername,
                        role = normalizeRole(dto.role),
                    )
                _state.value = SessionState.SignedIn(user)
                Outcome.Ok(user)
            }
            is Outcome.Err -> {
                if (outcome.error == ApiError.Unauthorized) {
                    clearLocalSession()
                } else {
                    _state.value = SessionState.SignedOut
                }
                outcome
            }
        }
    }

    internal data class LogoutSnapshot(
        val serverUrl: String?,
        val cookieHeader: String?,
    )

    /**
     * Clears the local cookie, state and caches immediately without suspending, and snapshots
     * what the best-effort server logout needs. Cancellation can never skip this cleanup.
     */
    internal fun clearSessionForSignOut(): LogoutSnapshot {
        val serverUrl =
            activeServerUrl
                ?: runCatching { runBlocking { settings.serverUrl.first() } }.getOrNull()
        val cookieHeader =
            serverUrl?.let { url ->
                runCatching {
                    val api = apiClientFor(url)
                    val cookies = cookieJar.loadForRequest(api.apiBaseUrl)
                    cookies.takeIf { it.isNotEmpty() }?.joinToString("; ") { "${it.name}=${it.value}" }
                }.getOrNull()
            }
        clearLocalSession()
        return LogoutSnapshot(serverUrl, cookieHeader)
    }

    /**
     * Calls `POST /admin/api/logout` (best effort) and always clears the local session.
     * Server URL and username stay saved for the next sign-in.
     */
    suspend fun signOut(): Outcome<Unit> = finishSignOut(clearSessionForSignOut())

    internal suspend fun finishSignOut(snapshot: LogoutSnapshot): Outcome<Unit> {
        val serverUrl = snapshot.serverUrl ?: return Outcome.Err(ApiError.Offline)
        return withContext(NonCancellable) {
            val api =
                try {
                    apiClientFor(serverUrl)
                } catch (error: Exception) {
                    return@withContext Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
                }
            try {
                withTimeoutOrNull(logoutTimeoutMillis) {
                    when (
                        val outcome =
                            api.outcome {
                                api.create(AuthApi::class.java).logout(snapshot.cookieHeader)
                            }
                    ) {
                        is Outcome.Ok -> Outcome.Ok(Unit)
                        is Outcome.Err -> outcome
                    }
                } ?: Outcome.Err(ApiError.Offline)
            } catch (_: CancellationException) {
                Outcome.Err(ApiError.Offline)
            } catch (error: Exception) {
                Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
            }
        }
    }

    /** Collects 401 session-expired events from any request made with the app's ApiClient. */
    fun observeSessionExpiry(scope: CoroutineScope): Job =
        scope.launch {
            sessionExpired.collect {
                clearLocalSession()
            }
        }

    private fun clearLocalSession() {
        activeServerUrl = null
        cookieJar.clear()
        _state.value = SessionState.SignedOut
        onSessionCleared()
    }

    companion object {
        const val DEFAULT_LOGOUT_TIMEOUT_MILLIS = 1_000L
    }
}
