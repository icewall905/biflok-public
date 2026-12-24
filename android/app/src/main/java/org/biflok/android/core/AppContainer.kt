package org.biflok.android.core

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.preferencesDataStoreFile
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import org.biflok.android.BuildConfig
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ConnectivityManagerNetworkStatus
import org.biflok.android.core.net.OkHttpHealthProbe
import org.biflok.android.core.net.Reachability
import org.biflok.android.core.net.SecureCookieStore
import org.biflok.android.core.net.SessionCookieJar
import org.biflok.android.core.net.SessionEvents
import org.biflok.android.core.net.TinkCookieCipher
import org.biflok.android.core.settings.AppSettings
import org.biflok.android.feature.assist.AssistRequests
import org.biflok.android.feature.auth.SessionRepository
import org.biflok.android.feature.desktop.RemoteClient
import org.biflok.android.feature.desktop.RemoteLink
import org.biflok.android.feature.hive.EventsClient
import org.biflok.android.feature.location.LocationSharing
import org.biflok.android.feature.mailtriage.MailboxLocalCache
import org.biflok.android.feature.mailtriage.RoomMailboxLocalCache
import org.biflok.android.feature.today.FeedCursorStore
import org.biflok.android.feature.widget.WidgetRefresh
import org.biflok.android.feature.widget.WidgetStore
import retrofit2.Retrofit
import java.util.concurrent.CopyOnWriteArrayList

/** Manual dependency container; one instance per app process. */
class AppContainer(
    context: Context,
) {
    private val appContext = context.applicationContext

    private val dataStore: DataStore<Preferences> =
        PreferenceDataStoreFactory.create(
            produceFile = { appContext.preferencesDataStoreFile(SETTINGS_FILE_NAME) },
        )

    private val cookieCipher = TinkCookieCipher.fromAndroidKeystore(appContext)

    val secureCookieStore = SecureCookieStore(dataStore, cookieCipher)

    val appSettings = AppSettings(dataStore, secureCookieStore)

    val cookieJar = SessionCookieJar(secureCookieStore)

    private val sessionEvents = SessionEvents()

    val sessionExpired: SharedFlow<Unit> = sessionEvents.expired

    val apiClient =
        ApiClient(
            serverUrl = ApiClient.DEFAULT_SERVER_URL,
            cookieJar = cookieJar,
            sessionEvents = sessionEvents,
        )

    val reachability =
        Reachability(
            networkStatus = ConnectivityManagerNetworkStatus(appContext),
            healthProbe = OkHttpHealthProbe(),
            serverUrlProvider = { appSettings.serverUrl.first() },
        )

    /** Android asking for its assistant; the chat answers by listening. */
    val assistRequests = AssistRequests()

    /** App-lifetime scope for fire-and-forget startup hooks (not tied to an Activity). */
    val applicationScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    /** Shared feed cursor store; the session-clear hook below resets its cursor and seen ids. */
    val feedCursorStore: FeedCursorStore by lazy { FeedCursorStore.from(appContext) }

    /** On-device mailbox cache; the session-clear hook below clears all cached mail. */
    val mailboxLocalCache: MailboxLocalCache by lazy { RoomMailboxLocalCache(appContext) }

    private val eventsClients = mutableMapOf<String, EventsClient>()

    private val remoteClients = mutableMapOf<String, RemoteClient>()

    /** The phone socket last handed out; RemoteTurnService follows a phone turn through it. */
    @Volatile
    var activeRemoteLink: RemoteLink? = null
        private set

    private val sessionCacheClearHooks = CopyOnWriteArrayList<() -> Unit>()

    /** Registers work that must run when the session is cleared (401, sign-out, expiry). */
    fun registerSessionCacheClearHook(hook: () -> Unit) {
        sessionCacheClearHooks += hook
    }

    private fun clearSessionCaches() {
        sessionCacheClearHooks.forEach { hook -> hook() }
    }

    init {
        registerSessionCacheClearHook {
            clearFeedCursorOnSessionClear()
            clearMailboxCacheOnSessionClear()
            clearWidgetsOnSessionClear()
            clearEventsClients()
            closeRemoteClients()
            // Expiry or sign-out: no uploads without a session. The switch stays as it was on
            // expiry, so sharing resumes after signing in again.
            LocationSharing.stop(appContext)
        }
    }

    private fun clearFeedCursorOnSessionClear() {
        try {
            runBlocking(Dispatchers.IO) {
                feedCursorStore.clear()
            }
        } catch (_: CancellationException) {
            // Session cleanup is synchronous and must not propagate cancellation into sign-out.
        } catch (_: Exception) {
            // Cache clearing is best effort and must not block sign-out or session expiry.
        }
    }

    private fun clearMailboxCacheOnSessionClear() {
        try {
            runBlocking(Dispatchers.IO) {
                mailboxLocalCache.clear()
            }
        } catch (_: CancellationException) {
            // Session cleanup is synchronous and must not propagate cancellation into sign-out.
        } catch (_: Exception) {
            // Cache clearing is best effort and must not block sign-out or session expiry.
        }
    }

    private fun clearWidgetsOnSessionClear() {
        try {
            runBlocking(Dispatchers.IO) {
                WidgetStore.from(appContext).signOut()
            }
        } catch (_: CancellationException) {
            // Session cleanup is synchronous and must not propagate cancellation into sign-out.
        } catch (_: Exception) {
            // Cache clearing is best effort and must not block sign-out or session expiry.
        }
        applicationScope.launch { runCatching { WidgetRefresh.redraw(appContext) } }
    }

    private fun clearEventsClients() {
        val clients =
            synchronized(eventsClients) {
                eventsClients.values.toList().also { eventsClients.clear() }
            }
        clients.forEach { client ->
            try {
                client.close()
            } catch (_: Exception) {
                // Closing a stream is best effort during session cleanup.
            }
        }
    }

    private fun closeRemoteClients() {
        val clients =
            synchronized(remoteClients) {
                remoteClients.values.toList().also {
                    remoteClients.clear()
                    activeRemoteLink = null
                }
            }
        clients.forEach { client ->
            try {
                client.close()
            } catch (_: Exception) {
                // Closing a socket is best effort during session cleanup.
            }
        }
    }

    /** One app-scoped session owner shared by the sign-in screen, navigation and future features. */
    val sessionRepository =
        SessionRepository(
            settings = appSettings,
            cookieJar = cookieJar,
            apiClientFor = ::apiClientFor,
            sessionExpired = sessionExpired,
            onSessionCleared = ::clearSessionCaches,
        )

    val okHttpClient: OkHttpClient get() = apiClient.okHttpClient

    val retrofit: Retrofit get() = apiClient.retrofit

    /** Builds a client for the server URL chosen on the sign-in screen, sharing auth storage. */
    fun apiClientFor(serverUrl: String): ApiClient =
        ApiClient(
            serverUrl = serverUrl,
            cookieJar = cookieJar,
            sessionEvents = sessionEvents,
        )

    /** One app-scoped live events stream per active server URL, shared by the Hive screens. */
    fun eventsClientFor(serverUrl: String): EventsClient {
        val stale = mutableListOf<EventsClient>()
        val client =
            synchronized(eventsClients) {
                val iterator = eventsClients.entries.iterator()
                while (iterator.hasNext()) {
                    val entry = iterator.next()
                    if (entry.key != serverUrl) {
                        stale += entry.value
                        iterator.remove()
                    }
                }
                eventsClients.getOrPut(serverUrl) { EventsClient(apiClientFor(serverUrl)) }
            }
        stale.forEach { it.close() }
        return client
    }

    /**
     * One phone socket (`/admin/api/desktop/remote`) per server URL, shared by the Desktop list,
     * the remote screen and RemoteTurnService so a phone turn survives leaving the screen.
     */
    fun remoteLinkFor(serverUrl: String): RemoteLink {
        val stale = mutableListOf<RemoteClient>()
        val client =
            synchronized(remoteClients) {
                val iterator = remoteClients.entries.iterator()
                while (iterator.hasNext()) {
                    val entry = iterator.next()
                    if (entry.key != serverUrl) {
                        stale += entry.value
                        iterator.remove()
                    }
                }
                remoteClients
                    .getOrPut(serverUrl) {
                        val api = apiClientFor(serverUrl)
                        RemoteClient(
                            okHttpClient = api.okHttpClient,
                            socketUrl = RemoteClient.socketUrl(api.apiBaseUrl),
                            scope = applicationScope,
                            clientVersion = BuildConfig.VERSION_NAME,
                        )
                    }.also { activeRemoteLink = it }
            }
        stale.forEach { it.close() }
        return client
    }

    companion object {
        private const val SETTINGS_FILE_NAME = "biflok_settings"
    }
}
