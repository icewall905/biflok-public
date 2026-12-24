package org.biflok.android.feature.assist

import android.os.SystemClock
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.getAndUpdate

/**
 * Android's call for its assistant, held until the chat is on screen and unlocked.
 *
 * It travels inside the process and never in an intent or a `biflok://` link: links are open to
 * any web page, and none of them may turn the microphone on.
 */
class AssistRequests(
    private val nowMillis: () -> Long = SystemClock::elapsedRealtime,
) {
    private val _pending = MutableStateFlow<Long?>(null)

    /** When the unanswered request was made; null when there is none. */
    val pending: StateFlow<Long?> = _pending.asStateFlow()

    fun request() {
        _pending.value = nowMillis()
    }

    /** Takes the request; false when there is none or it has waited too long to still be wanted. */
    fun take(): Boolean {
        val at = _pending.getAndUpdate { null } ?: return false
        return nowMillis() - at <= MAX_AGE_MILLIS
    }

    companion object {
        const val MAX_AGE_MILLIS = 60_000L
    }
}
