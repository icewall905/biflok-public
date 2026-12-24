package org.biflok.android.feature.location

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import kotlinx.coroutines.launch
import org.biflok.android.BiflokApp

/**
 * Resumes sharing after a restart or an app update, but only with "Allow all the time": without
 * background location the phone may not report from here, so the app resumes it when next opened.
 * Only for the account the switch was turned on for.
 */
class LocationBootReceiver : BroadcastReceiver() {
    override fun onReceive(
        context: Context,
        intent: Intent,
    ) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        if (!LocationSharing.hasBackgroundPermission(context)) return
        val app = context.applicationContext as? BiflokApp ?: return
        val pending = goAsync()
        app.container.applicationScope.launch {
            try {
                resumeLocationSharing(app.container.appSettings, AndroidLocationServiceControl(app))
            } finally {
                pending.finish()
            }
        }
    }
}
