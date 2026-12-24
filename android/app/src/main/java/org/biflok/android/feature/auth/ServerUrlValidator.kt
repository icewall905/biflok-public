package org.biflok.android.feature.auth

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

sealed interface ServerUrlValidation {
    data class Valid(
        val normalized: String,
    ) : ServerUrlValidation

    data class Invalid(
        val message: String,
    ) : ServerUrlValidation
}

/** Validates and normalizes the Biflok server URL per 06 §6.2 and 01. */
object ServerUrlValidator {
    val ALLOWED_CLEARTEXT_HOSTS: Set<String> = setOf("192.0.2.166", "localhost", "10.0.2.2")

    fun validate(raw: String): ServerUrlValidation {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) {
            return ServerUrlValidation.Invalid("Enter the Biflok server URL.")
        }
        val url =
            trimmed.toHttpUrlOrNull()
                ?: return ServerUrlValidation.Invalid(
                    "Enter a valid server URL, like https://biflok.example.",
                )
        if (url.username.isNotEmpty() || url.password.isNotEmpty()) {
            return ServerUrlValidation.Invalid("Remove the username and password from the server URL.")
        }
        if (url.query != null || url.fragment != null) {
            return ServerUrlValidation.Invalid("Enter the server URL without a query or fragment.")
        }
        val host = url.host.lowercase()
        if (host.isEmpty()) {
            return ServerUrlValidation.Invalid("Enter a valid server URL, like https://biflok.example.")
        }
        if (url.scheme == "http" && host !in ALLOWED_CLEARTEXT_HOSTS) {
            return ServerUrlValidation.Invalid(
                "Plain http:// is only allowed for 192.0.2.166, localhost and 10.0.2.2. Use https:// instead.",
            )
        }
        return ServerUrlValidation.Valid(url.toString().trimEnd('/'))
    }
}
