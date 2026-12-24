package org.biflok.android.core.net

import android.content.Context
import androidx.datastore.preferences.core.edit
import com.google.crypto.tink.Aead
import com.google.crypto.tink.RegistryConfiguration
import com.google.crypto.tink.aead.AeadConfig
import com.google.crypto.tink.aead.AeadKeyTemplates
import com.google.crypto.tink.integration.android.AndroidKeysetManager
import kotlinx.coroutines.flow.first
import kotlinx.serialization.Serializable
import org.biflok.android.core.json.BiflokJson
import java.io.IOException
import java.security.GeneralSecurityException
import java.util.Base64

interface CookieCipher {
    fun encrypt(plaintext: ByteArray): ByteArray

    fun decrypt(ciphertext: ByteArray): ByteArray
}

class TinkCookieCipher private constructor(
    private val aead: Aead,
) : CookieCipher {
    override fun encrypt(plaintext: ByteArray): ByteArray = aead.encrypt(plaintext, ASSOCIATED_DATA)

    override fun decrypt(ciphertext: ByteArray): ByteArray = aead.decrypt(ciphertext, ASSOCIATED_DATA)

    companion object {
        private val ASSOCIATED_DATA = "biflok_session_cookie".toByteArray()

        private const val KEYSET_NAME = "biflok_cookie_keyset"
        private const val PREF_FILE_NAME = "biflok_cookie_keyset_prefs"
        private const val MASTER_KEY_URI = "android-keystore://biflok_cookie_master_key"

        fun fromAead(aead: Aead): CookieCipher = TinkCookieCipher(aead)

        /** Production path: Android Keystore master key wrapping a Tink AES256_GCM keyset. */
        @Throws(GeneralSecurityException::class, IOException::class)
        fun fromAndroidKeystore(context: Context): CookieCipher {
            AeadConfig.register()
            val keysetHandle =
                AndroidKeysetManager
                    .Builder()
                    .withSharedPref(context, KEYSET_NAME, PREF_FILE_NAME)
                    .withKeyTemplate(AeadKeyTemplates.AES256_GCM)
                    .withMasterKeyUri(MASTER_KEY_URI)
                    .build()
                    .keysetHandle
            return TinkCookieCipher(keysetHandle.getPrimitive(RegistryConfiguration.get(), Aead::class.java))
        }
    }
}

@Serializable
data class StoredSessionCookie(
    val url: String,
    val cookie: String,
)

class SecureCookieStore(
    private val dataStore: androidx.datastore.core.DataStore<androidx.datastore.preferences.core.Preferences>,
    private val cipher: CookieCipher,
) {
    suspend fun load(): StoredSessionCookie? {
        val encrypted =
            dataStore.data.first()[COOKIE_KEY]
                ?: return null
        return try {
            val bytes = Base64.getDecoder().decode(encrypted)
            BiflokJson.decodeFromString(StoredSessionCookie.serializer(), cipher.decrypt(bytes).decodeToString())
        } catch (_: Exception) {
            // A corrupt or undecryptable value must not keep the app locked out.
            clear()
            null
        }
    }

    suspend fun save(cookie: StoredSessionCookie) {
        val plaintext = BiflokJson.encodeToString(StoredSessionCookie.serializer(), cookie).encodeToByteArray()
        val encrypted = Base64.getEncoder().encodeToString(cipher.encrypt(plaintext))
        dataStore.edit { preferences -> preferences[COOKIE_KEY] = encrypted }
    }

    suspend fun clear() {
        dataStore.edit { preferences -> preferences.remove(COOKIE_KEY) }
    }

    internal suspend fun readEncrypted(): String? = dataStore.data.first()[COOKIE_KEY]

    companion object {
        internal const val COOKIE_KEY_NAME = "secure_session_cookie"
        internal val COOKIE_KEY =
            androidx.datastore.preferences.core
                .stringPreferencesKey(COOKIE_KEY_NAME)
    }
}
