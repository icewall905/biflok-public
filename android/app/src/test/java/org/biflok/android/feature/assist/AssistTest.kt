package org.biflok.android.feature.assist

import android.content.Context
import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import org.biflok.android.BiflokApp
import org.biflok.android.MainActivity
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class AssistTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()

    @Test
    fun androidFindsBiflokAsAnAssistant() {
        for (action in listOf(Intent.ACTION_ASSIST, Intent.ACTION_VOICE_COMMAND)) {
            val found = context.packageManager.queryIntentActivities(Intent(action).setPackage(context.packageName), 0)
            assertEquals(listOf(AssistActivity::class.java.name), found.map { it.activityInfo.name })
        }
    }

    @Test
    fun assistOpensTheChatAndAsksItToListen() {
        val activity = Robolectric.buildActivity(AssistActivity::class.java, Intent(Intent.ACTION_ASSIST)).create().get()

        val started = shadowOf(activity).nextStartedActivity
        assertEquals(MainActivity::class.java.name, started.component?.className)
        assertEquals("biflok://chat", started.dataString)
        assertTrue(activity.isFinishing)
        assertTrue((context as BiflokApp).container.assistRequests.take())
    }

    @Test
    fun requestIsTakenOnceAndGoesStale() {
        var now = 0L
        val requests = AssistRequests { now }
        assertFalse(requests.take())
        requests.request()
        assertTrue(requests.take())
        assertFalse(requests.take())
        requests.request()
        now += AssistRequests.MAX_AGE_MILLIS + 1
        assertFalse(requests.take())
    }
}
