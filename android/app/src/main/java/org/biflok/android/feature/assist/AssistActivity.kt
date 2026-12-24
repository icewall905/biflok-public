package org.biflok.android.feature.assist

import android.app.Activity
import android.os.Bundle
import org.biflok.android.BiflokApp
import org.biflok.android.feature.widget.deepLinkIntent

/**
 * What Android starts when Biflok is the phone's assistant (`ACTION_ASSIST`) or a headset's voice
 * button is pressed. It draws nothing: it opens the chat, behind the app lock and sign-in like any
 * other way in, and asks it to listen.
 *
 * An activity is enough to hold the assistant role. A `VoiceInteractionService` would also have to
 * bring a `RecognitionService`, which would replace the phone's dictation for every other app.
 */
class AssistActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        (application as BiflokApp).container.assistRequests.request()
        startActivity(deepLinkIntent(this, "biflok://chat"))
        finish()
    }
}
