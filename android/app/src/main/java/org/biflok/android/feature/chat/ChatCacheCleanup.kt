package org.biflok.android.feature.chat

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import org.biflok.android.core.AppContainer
import java.util.Collections
import java.util.concurrent.ConcurrentHashMap

/**
 * Deterministic cleanup of the Room chat cache. Wire [register] at app/session startup so
 * signing out or an expired session clears the chat cache even if the Chat screen was never
 * opened in this process.
 */
object ChatCacheCleanup {
    private val registeredKeys: MutableSet<Any> =
        Collections.newSetFromMap(ConcurrentHashMap<Any, Boolean>())

    /** Suspending deterministic clear of the shared chat database. */
    suspend fun clear(context: Context) {
        val database = ChatDatabase.get(context.applicationContext)
        withContext(Dispatchers.IO) {
            database.clearAllTables()
        }
    }

    /** Synchronous variant for the container's `() -> Unit` session-clear hook. */
    fun clearBlocking(context: Context) {
        runBlocking {
            clear(context)
        }
    }

    /**
     * Registers the chat cache clear hook once per [AppContainer].
     * Call from app/session startup (for example in AppContainer init or BiflokApp.onCreate),
     * not only from the Chat screen factory.
     */
    fun register(
        container: AppContainer,
        context: Context,
        registerHook: (() -> Unit) -> Unit = container::registerSessionCacheClearHook,
    ) {
        registerHooks(registerHook, context, key = container)
    }

    internal fun registerHooks(
        registerHook: (() -> Unit) -> Unit,
        context: Context,
        key: Any = context.applicationContext,
    ) {
        if (!registeredKeys.add(key)) return
        val appContext = context.applicationContext
        registerHook { clearBlocking(appContext) }
    }
}
