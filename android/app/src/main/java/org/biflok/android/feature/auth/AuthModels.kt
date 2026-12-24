package org.biflok.android.feature.auth

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

const val ROLE_ADMIN = "admin"
const val ROLE_VIEWER = "viewer"

data class AuthUser(
    val username: String,
    val role: String,
) {
    val isAdmin: Boolean
        get() = role.equals(ROLE_ADMIN, ignoreCase = true)
}

sealed interface SessionState {
    data object SignedOut : SessionState

    data class SignedIn(
        val user: AuthUser,
    ) : SessionState
}

sealed interface SignInResult {
    data class Success(
        val user: AuthUser,
        val serverUrl: String,
    ) : SignInResult

    data class InvalidUrl(
        val message: String,
    ) : SignInResult

    data class Failure(
        val error: org.biflok.android.core.net.ApiError,
    ) : SignInResult
}

@Serializable
data class LoginRequest(
    val username: String,
    val password: String,
)

@Serializable
data class AuthUserDto(
    val username: String? = null,
    val role: String? = null,
)

@Serializable
data class LogoutResponse(
    @SerialName("signed_out")
    val signedOut: Boolean = false,
)

internal fun normalizeRole(raw: String?): String = raw?.trim()?.lowercase()?.takeIf { it.isNotEmpty() } ?: ROLE_VIEWER
