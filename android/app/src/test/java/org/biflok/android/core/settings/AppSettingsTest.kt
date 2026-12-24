package org.biflok.android.core.settings

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.biflok.android.core.net.CookieCipher
import org.biflok.android.core.net.SecureCookieStore
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File
import java.nio.file.Files

class AppSettingsTest {
    private lateinit var directory: File
    private lateinit var scope: CoroutineScope
    private lateinit var dataStore: DataStore<Preferences>
    private lateinit var settings: AppSettings

    @Before
    fun setUp() {
        directory = Files.createTempDirectory("biflok-settings-test").toFile()
        scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
        dataStore =
            PreferenceDataStoreFactory.create(
                scope = scope,
                produceFile = { File(directory, "settings.preferences_pb") },
            )
        val cipher =
            object : CookieCipher {
                override fun encrypt(plaintext: ByteArray): ByteArray = plaintext.reversedArray()

                override fun decrypt(ciphertext: ByteArray): ByteArray = ciphertext.reversedArray()
            }
        settings = AppSettings(dataStore, SecureCookieStore(dataStore, cipher))
    }

    @After
    fun tearDown() {
        scope.cancel()
        directory.deleteRecursively()
    }

    @Test
    fun defaultsMatchPlan() =
        runBlocking {
            assertEquals("https://biflok.example", settings.serverUrl.first())
            assertEquals("", settings.username.first())
            assertTrue(settings.appLockEnabled.first())
            assertEquals(15, settings.pollIntervalMinutes.first())
            assertFalse(settings.notificationPermissionAsked.first())
            assertEquals(NotificationToggles(), settings.notificationToggles.first())
            assertTrue(NotificationToggles().mail)
            assertTrue(settings.notificationToggles.first().mail)
        }

    @Test
    fun updatesPersist() =
        runBlocking {
            assertEquals(null, settings.bottomTabs.first())
            settings.setBottomTabs(listOf("Turns", "Chat"))
            assertEquals(listOf("Turns", "Chat"), settings.bottomTabs.first())
            settings.setDesktopLetItDrive("workpc", true)
            settings.setDesktopWatch("laptop", true)
            settings.setDesktopWatch("laptop", false)
            assertEquals(DesktopToggles(letItDrive = true), settings.desktopToggles("workpc"))
            assertEquals(DesktopToggles(), settings.desktopToggles("laptop"))
            settings.setServerUrl("http://192.0.2.166:5992")
            settings.setUsername("hugo")
            settings.setAppLockEnabled(false)
            settings.setPollIntervalMinutes(30)
            settings.setNotificationPermissionAsked(true)
            settings.setNotificationToggles(
                NotificationToggles(
                    desktop = false,
                    mail = false,
                    mentions = true,
                    research = false,
                    runs = true,
                    reminders = false,
                ),
            )

            assertEquals("http://192.0.2.166:5992", settings.serverUrl.first())
            assertEquals("hugo", settings.username.first())
            assertFalse(settings.appLockEnabled.first())
            assertEquals(30, settings.pollIntervalMinutes.first())
            assertTrue(settings.notificationPermissionAsked.first())
            val toggles = settings.notificationToggles.first()
            assertFalse(toggles.desktop)
            assertFalse(toggles.mail)
            assertTrue(toggles.mentions)
            assertFalse(toggles.research)
            assertTrue(toggles.runs)
            assertFalse(toggles.reminders)
        }

    @Test
    fun mailNotificationTogglePersistsFalseAndTrueRoundTrip() =
        runBlocking {
            settings.setNotificationToggles(NotificationToggles(mail = false))
            assertFalse(settings.notificationToggles.first().mail)
            assertTrue(settings.notificationToggles.first().desktop)

            settings.setNotificationToggles(NotificationToggles(mail = true))
            assertTrue(settings.notificationToggles.first().mail)
        }
}
