package org.biflok.android.core.net

import kotlinx.coroutines.runBlocking
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.util.concurrent.atomic.AtomicReference

/**
 * OkHttp cookie jar that keeps only `biflok_session`, persisted encrypted through [SecureCookieStore].
 * Every other cookie the server (or any intermediary) sets is ignored.
 */
class SessionCookieJar(
    private val store: SecureCookieStore,
    private val now: () -> Long = System::currentTimeMillis,
) : CookieJar {
    private val lock = Any()
    private val cached = AtomicReference<Pair<HttpUrl, Cookie>?>(null)
    private var loaded = false

    override fun saveFromResponse(
        url: HttpUrl,
        cookies: List<Cookie>,
    ) {
        val session = cookies.firstOrNull { it.name == SESSION_COOKIE_NAME } ?: return
        synchronized(lock) {
            if (session.expiresAt <= now()) {
                cached.set(null)
                runBlocking { store.clear() }
            } else {
                cached.set(url to session)
                val stored = StoredSessionCookie(url.toString(), session.toString())
                runBlocking { store.save(stored) }
            }
            loaded = true
        }
    }

    override fun loadForRequest(url: HttpUrl): List<Cookie> {
        ensureLoaded()
        val pair = cached.get() ?: return emptyList()
        val cookie = pair.second
        if (cookie.expiresAt <= now()) {
            synchronized(lock) {
                if (cached.get()?.second === cookie) {
                    cached.set(null)
                    runBlocking { store.clear() }
                }
            }
            return emptyList()
        }
        return if (cookie.matches(url)) listOf(cookie) else emptyList()
    }

    /** Clears the in-memory and persisted session cookie. */
    fun clear() {
        synchronized(lock) {
            cached.set(null)
            loaded = true
            runBlocking { store.clear() }
        }
    }

    private fun ensureLoaded() {
        if (loaded) return
        synchronized(lock) {
            if (loaded) return
            val restored =
                runBlocking { store.load() }?.let { stored ->
                    val url = stored.url.toHttpUrlOrNull() ?: return@let null
                    val cookie = Cookie.parse(url, stored.cookie) ?: return@let null
                    if (cookie.name != SESSION_COOKIE_NAME) return@let null
                    url to cookie
                }
            cached.set(restored)
            loaded = true
        }
    }

    companion object {
        const val SESSION_COOKIE_NAME = "biflok_session"
    }
}
