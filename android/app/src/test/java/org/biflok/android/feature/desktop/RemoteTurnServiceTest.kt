package org.biflok.android.feature.desktop

import android.Manifest
import android.app.Application
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.flow.update
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class RemoteTurnServiceTest {
    private val context: Context = ApplicationProvider.getApplicationContext()
    private lateinit var link: FakeRemoteLink
    private val originalProvider = RemoteTurnService.linkProvider

    @Before
    fun setUp() {
        shadowOf(context as Application).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        link = FakeRemoteLink(reduceLocalTurn(connectedState(), "t1", "hi"))
        RemoteTurnService.linkProvider = { link }
    }

    @After
    fun tearDown() {
        RemoteTurnService.linkProvider = originalProvider
    }

    private fun intent(action: String) =
        Intent(context, RemoteTurnService::class.java).setAction(action).putExtra(RemoteTurnService.EXTRA_SESSION, OWN_SESSION.id)

    private fun notificationText(id: Int): String? {
        val manager = context.getSystemService(NotificationManager::class.java)
        return shadowOf(manager)
            .allNotifications
            .firstOrNull { n -> shadowOf(manager).activeNotifications.any { it.id == id && it.notification == n } }
            ?.extras
            ?.getCharSequence("android.text")
            ?.toString()
    }

    @Test
    fun followsThePhoneTurnStopsAndConfirmsThenEnds() {
        val controller = Robolectric.buildService(RemoteTurnService::class.java, intent(RemoteTurnService.ACTION_START))
        val service = controller.create().startCommand(0, 1).get()
        shadowOf(android.os.Looper.getMainLooper()).idle()
        assertEquals(1, link.holders)
        assertEquals("Sending to the PC…", notificationText(RemoteTurnService.ONGOING_ID))
        val foreground = shadowOf(service).lastForegroundNotification
        assertTrue(foreground != null && foreground.actions.any { it.title == "Stop" })

        link.state.update { reduceRemote(it, ServerTurnStatus(re = "t1", state = "thinking")) }
        link.state.update { it.copy(confirm = PendingConfirm("a1", "t1", "Delete the file?", "irreversible")) }
        shadowOf(android.os.Looper.getMainLooper()).idle()
        assertEquals("Delete the file?", notificationText(RemoteTurnService.CONFIRM_ID))

        controller.withIntent(intent(RemoteTurnService.ACTION_STOP)).startCommand(0, 2)
        assertTrue("cancel:t1" in link.calls)

        controller
            .withIntent(
                intent(RemoteTurnService.ACTION_CONFIRM)
                    .putExtra(RemoteTurnService.EXTRA_ACTION_ID, "a1")
                    .putExtra(RemoteTurnService.EXTRA_OK, true),
            ).startCommand(0, 3)
        shadowOf(android.os.Looper.getMainLooper()).idle()
        assertTrue("confirm:a1:true" in link.calls)
        assertEquals(null, notificationText(RemoteTurnService.CONFIRM_ID))

        link.state.update { reduceRemote(it, ServerTurnReply(re = "t1", text = "Done.")) }
        shadowOf(android.os.Looper.getMainLooper()).idle()
        assertTrue(shadowOf(service).isStoppedBySelf)
        controller.destroy()
        assertEquals(0, link.holders)
    }

    @Test
    fun stepTextUsesTheLatestAction() {
        var state = reduceRemote(connectedState(), ServerTurnStarted(id = "t", origin = "phone", text = "x"))
        state = reduceRemote(state, ServerTurnStatus(re = "t", state = "acting", step = 2))
        state = reduceRemote(state, ServerAction(id = "a", re = "t", tool = "desktop.click", why = "Open Downloads"))
        assertEquals("Step 2 · Open Downloads", RemoteTurnNotifications.stepText(state))
        assertEquals("Desktop Bee on Hugo's PC", RemoteTurnNotifications.title(state))
        assertEquals("biflok://desktop/abc", RemoteTurnNotifications.deepLink("abc"))
    }
}
