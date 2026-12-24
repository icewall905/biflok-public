package org.biflok.android.feature.location

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import org.biflok.android.core.settings.LocationPreferences

/**
 * Signing out ends sharing on this phone: the service stops before the session is cleared, so it
 * never uploads with another account's cookie, and the switch goes off, so the next app open does
 * not start it for whoever signs in next.
 */
class LocationSignOut(
    private val preferences: LocationPreferences,
    private val service: LocationServiceControl,
    private val scope: CoroutineScope,
) {
    fun run(): Job {
        service.stop()
        return scope.launch { preferences.setLocationSharing(false) }
    }
}
