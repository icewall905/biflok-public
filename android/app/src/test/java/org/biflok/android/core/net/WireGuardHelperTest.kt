package org.biflok.android.core.net

import android.content.Intent
import android.provider.Settings
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class WireGuardHelperTest {
    private class FakeIntentLauncher(
        private val launchResult: (Intent) -> Boolean = { true },
        private val throwOnLaunch: Boolean = false,
    ) : IntentLauncher {
        val launched = mutableListOf<Intent>()

        override fun launch(intent: Intent): Boolean {
            launched += intent
            if (throwOnLaunch) throw RuntimeException("launcher exploded")
            return launchResult(intent)
        }
    }

    @Test
    fun opensWireGuardPackageLauncherIntentWithoutResolvePreflight() {
        val launcher = FakeIntentLauncher()
        val helper = WireGuardHelper(launcher, appPackageName = "org.biflok.android")

        assertTrue(helper.open())

        assertEquals(1, launcher.launched.size)
        val intent = launcher.launched.single()
        assertEquals(Intent.ACTION_MAIN, intent.action)
        assertEquals(WIREGUARD_PACKAGE_NAME, intent.`package`)
        assertTrue(intent.categories?.contains(Intent.CATEGORY_LAUNCHER) == true)
    }

    @Test
    fun fallsBackToAppDetailsWhenWireGuardLaunchReturnsFalse() {
        val launcher =
            FakeIntentLauncher(
                launchResult = { intent -> intent.`package` != WIREGUARD_PACKAGE_NAME },
            )
        val helper = WireGuardHelper(launcher, appPackageName = "org.biflok.android")

        assertTrue(helper.open())

        assertEquals(2, launcher.launched.size)
        val intent = launcher.launched.last()
        assertEquals(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, intent.action)
        assertEquals("package:org.biflok.android", intent.dataString)
    }

    @Test
    fun fallsBackToSystemSettingsWhenAppDetailsUnavailable() {
        val launcher =
            FakeIntentLauncher(
                launchResult = { intent ->
                    intent.action != Intent.ACTION_MAIN &&
                        intent.action != Settings.ACTION_APPLICATION_DETAILS_SETTINGS
                },
            )
        val helper = WireGuardHelper(launcher, appPackageName = "org.biflok.android")

        assertTrue(helper.open())

        assertEquals(3, launcher.launched.size)
        assertEquals(Settings.ACTION_SETTINGS, launcher.launched.last().action)
    }

    @Test
    fun neverThrowsWhenLaunchFailsForEveryCandidate() {
        val launcher = FakeIntentLauncher(throwOnLaunch = true)
        val helper = WireGuardHelper(launcher, appPackageName = "org.biflok.android")

        assertFalse(helper.open())
        assertEquals(3, launcher.launched.size)
    }

    @Test
    fun returnsFalseWhenNoLaunchSucceeds() {
        val launcher = FakeIntentLauncher(launchResult = { false })
        val helper = WireGuardHelper(launcher, appPackageName = "org.biflok.android")

        assertFalse(helper.open())
        assertEquals(3, launcher.launched.size)
    }
}
