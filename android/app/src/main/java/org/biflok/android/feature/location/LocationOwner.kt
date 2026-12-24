package org.biflok.android.feature.location

import kotlinx.coroutines.flow.first
import org.biflok.android.core.settings.LocationPreferences

/**
 * Whether this phone may share now: the switch is on and was turned on for the account signed in
 * on the phone. A switch left on for another account (an expired session, then someone else signed
 * in) is cleared, so the phone never reports as the wrong person.
 */
suspend fun LocationPreferences.sharingAllowedForCurrentAccount(): Boolean {
    if (!locationSharing.first()) return false
    val owner = locationSharingOwner.first()
    val account = username.first().trim()
    if (owner != null && account.isNotEmpty() && owner == account) return true
    setLocationSharing(false)
    return false
}

/** Starts sharing when the switch belongs to the signed-in account; true when it started. */
suspend fun resumeLocationSharing(
    preferences: LocationPreferences,
    service: LocationServiceControl,
): Boolean {
    if (!preferences.sharingAllowedForCurrentAccount()) return false
    service.start()
    return true
}
