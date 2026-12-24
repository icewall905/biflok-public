package org.biflok.android.core.net

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import com.google.crypto.tink.Aead
import com.google.crypto.tink.KeysetHandle
import com.google.crypto.tink.RegistryConfiguration
import com.google.crypto.tink.aead.AeadConfig
import com.google.crypto.tink.aead.AeadKeyTemplates
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import okhttp3.Cookie
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.util.Base64

class SessionCookieJarTest {
    private lateinit var directory: File
    private lateinit var scope: CoroutineScope
    private lateinit var dataStore: DataStore<Preferences>
    private lateinit var cipher: CookieCipher
    private lateinit var store: SecureCookieStore

    @Before
    fun setUp() {
        directory = Files.createTempDirectory("biflok-cookie-test").toFile()
        scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
        dataStore =
            PreferenceDataStoreFactory.create(
                scope = scope,
                produceFile = { File(directory, "cookies.preferences_pb") },
            )
        AeadConfig.register()
        val aead: Aead =
            KeysetHandle
                .generateNew(AeadKeyTemplates.AES256_GCM)
                .getPrimitive(RegistryConfiguration.get(), Aead::class.java)
        cipher = TinkCookieCipher.fromAead(aead)
        store = SecureCookieStore(dataStore, cipher)
    }

    @After
    fun tearDown() {
        scope.cancel()
        directory.deleteRecursively()
    }

    @Test
    fun persistsOnlySessionCookieEncrypted() {
        val jar = SessionCookieJar(store)
        val url = "https://biflok.example/admin/api/login".toHttpUrl()
        val token = "session-token-plaintext-value-1234567890"
        val session =
            Cookie
                .Builder()
                .name(SessionCookieJar.SESSION_COOKIE_NAME)
                .value(token)
                .domain("biflok.example")
                .path("/admin/api")
                .secure()
                .expiresAt(System.currentTimeMillis() + 60_000)
                .build()
        val other =
            Cookie
                .Builder()
                .name("tracking")
                .value("should-never-be-stored")
                .domain("biflok.example")
                .path("/")
                .build()

        jar.saveFromResponse(url, listOf(session, other))

        val encrypted = runBlocking { store.readEncrypted() }
        assertNotNull(encrypted)
        assertFalse(encrypted!!.contains(token))
        assertFalse(encrypted.contains("biflok_session"))
        assertFalse(encrypted.contains("tracking"))
        val rawCiphertext = Base64.getDecoder().decode(encrypted)
        assertTrue(rawCiphertext.isNotEmpty())
        assertFalse(String(rawCiphertext, Charsets.ISO_8859_1).contains(token))

        val loaded = jar.loadForRequest("https://biflok.example/admin/api/session".toHttpUrl())
        assertEquals(listOf(SessionCookieJar.SESSION_COOKIE_NAME), loaded.map { it.name })
        assertEquals(token, loaded.single().value)

        // Same cookie jar must not return a cookie to another path.
        assertTrue(jar.loadForRequest("https://biflok.example/other".toHttpUrl()).isEmpty())
    }

    @Test
    fun restoresEncryptedCookieInNewJarInstance() {
        val url = "https://biflok.example/admin/api/login".toHttpUrl()
        val token = "restored-token-abcdefghijklmnopqrstuvwxyz"
        val cookie =
            Cookie
                .Builder()
                .name(SessionCookieJar.SESSION_COOKIE_NAME)
                .value(token)
                .domain("biflok.example")
                .path("/admin/api")
                .secure()
                .expiresAt(System.currentTimeMillis() + 60_000)
                .build()
        SessionCookieJar(store).saveFromResponse(url, listOf(cookie))

        val restored = SessionCookieJar(store).loadForRequest("https://biflok.example/admin/api/me".toHttpUrl())
        assertEquals(token, restored.single().value)
    }

    @Test
    fun ignoresCookiesOtherThanSession() {
        val jar = SessionCookieJar(store)
        val url = "https://biflok.example/admin/api/login".toHttpUrl()
        val other =
            Cookie
                .Builder()
                .name("other")
                .value("ignored")
                .domain("biflok.example")
                .path("/admin/api")
                .expiresAt(System.currentTimeMillis() + 60_000)
                .build()

        jar.saveFromResponse(url, listOf(other))

        assertNull(runBlocking { store.readEncrypted() })
        assertTrue(jar.loadForRequest("https://biflok.example/admin/api/session".toHttpUrl()).isEmpty())
    }

    @Test
    fun expiredSessionCookieIsCleared() {
        val jar = SessionCookieJar(store)
        val url = "https://biflok.example/admin/api/login".toHttpUrl()
        val tokenCookie =
            Cookie
                .Builder()
                .name(SessionCookieJar.SESSION_COOKIE_NAME)
                .value("token")
                .domain("biflok.example")
                .path("/admin/api")
                .expiresAt(System.currentTimeMillis() + 60_000)
                .build()
        jar.saveFromResponse(url, listOf(tokenCookie))
        assertNotNull(runBlocking { store.readEncrypted() })

        val cleared =
            Cookie
                .Builder()
                .name(SessionCookieJar.SESSION_COOKIE_NAME)
                .value("")
                .domain("biflok.example")
                .path("/admin/api")
                .expiresAt(0)
                .build()
        jar.saveFromResponse(url, listOf(cleared))

        assertNull(runBlocking { store.readEncrypted() })
        assertTrue(jar.loadForRequest("https://biflok.example/admin/api/session".toHttpUrl()).isEmpty())
    }

    @Test
    fun clearRemovesPersistedCookie() {
        val jar = SessionCookieJar(store)
        val url = "https://biflok.example/admin/api/login".toHttpUrl()
        val cookie =
            Cookie
                .Builder()
                .name(SessionCookieJar.SESSION_COOKIE_NAME)
                .value("token")
                .domain("biflok.example")
                .path("/admin/api")
                .expiresAt(System.currentTimeMillis() + 60_000)
                .build()
        jar.saveFromResponse(url, listOf(cookie))

        jar.clear()

        assertNull(runBlocking { store.readEncrypted() })
        assertTrue(SessionCookieJar(store).loadForRequest("https://biflok.example/admin/api/me".toHttpUrl()).isEmpty())
    }

    @Test
    fun cipherRoundTripsBytes() {
        val plaintext = "hello cookie".toByteArray()
        val encrypted = cipher.encrypt(plaintext)
        assertFalse(encrypted.contentEquals(plaintext))
        assertTrue(cipher.decrypt(encrypted).contentEquals(plaintext))
    }
}
