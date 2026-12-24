package org.biflok.android.core.testing

import android.os.Looper
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import org.robolectric.Shadows.shadowOf

/**
 * `waitUntil` that also runs the main looper's queue on every check.
 *
 * Compose's `waitUntil` only advances its frame clock. A view model's coroutine that resumes
 * after a network reply is posted to the main looper, and when no frame is pending nothing
 * runs that queue, so the wait could time out with the reply already in (CI showed a 200 in
 * 4 ms and a restore still pending 20 s later).
 */
fun ComposeContentTestRule.awaitMain(
    timeoutMillis: Long = 20_000,
    condition: () -> Boolean,
) {
    waitUntil(timeoutMillis) {
        shadowOf(Looper.getMainLooper()).idle()
        condition()
    }
}
