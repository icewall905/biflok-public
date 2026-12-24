package org.biflok.android.core.settings

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.SecureCookieStore

data class NotificationToggles(
    val desktop: Boolean = true,
    val mail: Boolean = true,
    val mentions: Boolean = true,
    val research: Boolean = true,
    val runs: Boolean = true,
    val reminders: Boolean = true,
)

/** The Desktop tab's two switches, remembered for each PC. */
data class DesktopToggles(
    val letItDrive: Boolean = false,
    val watch: Boolean = false,
)

/** The phone's side of location sharing: whether it reports, and how often. */
interface LocationPreferences {
    /** The account last signed in on this phone. */
    val username: Flow<String>

    val locationSharing: Flow<Boolean>

    /** The account the switch was turned on for; null when off. */
    val locationSharingOwner: Flow<String?>

    val locationIntervalMinutes: Flow<Int>

    /** On needs the [owner] account; off forgets it. */
    suspend fun setLocationSharing(
        on: Boolean,
        owner: String? = null,
    )

    suspend fun setLocationIntervalMinutes(minutes: Int)
}

class AppSettings(
    private val dataStore: DataStore<Preferences>,
    val secureCookieStore: SecureCookieStore,
) : LocationPreferences {
    override val locationSharing: Flow<Boolean> =
        dataStore.data.map { preferences -> preferences[LOCATION_SHARING] ?: false }

    override val locationIntervalMinutes: Flow<Int> =
        dataStore.data.map { preferences -> preferences[LOCATION_INTERVAL] ?: DEFAULT_LOCATION_INTERVAL_MINUTES }

    override val locationSharingOwner: Flow<String?> =
        dataStore.data.map { preferences -> preferences[LOCATION_SHARING_OWNER] }

    override suspend fun setLocationSharing(
        on: Boolean,
        owner: String?,
    ) {
        dataStore.edit { preferences ->
            val account = owner?.trim()?.takeIf { it.isNotEmpty() }
            preferences[LOCATION_SHARING] = on && account != null
            if (on && account != null) preferences[LOCATION_SHARING_OWNER] = account else preferences.remove(LOCATION_SHARING_OWNER)
        }
    }

    override suspend fun setLocationIntervalMinutes(minutes: Int) {
        dataStore.edit { it[LOCATION_INTERVAL] = minutes }
    }

    val serverUrl: Flow<String> =
        dataStore.data.map { preferences -> preferences[SERVER_URL] ?: ApiClient.DEFAULT_SERVER_URL }

    override val username: Flow<String> =
        dataStore.data.map { preferences -> preferences[USERNAME] ?: "" }

    val appLockEnabled: Flow<Boolean> =
        dataStore.data.map { preferences -> preferences[APP_LOCK] ?: true }

    /** Whether home screen widgets show names, subjects and numbers, or only counts. */
    val widgetDetails: Flow<Boolean> =
        dataStore.data.map { preferences -> preferences[WIDGET_DETAILS] ?: true }

    val pollIntervalMinutes: Flow<Int> =
        dataStore.data.map { preferences -> preferences[POLL_INTERVAL] ?: DEFAULT_POLL_INTERVAL_MINUTES }

    val notificationPermissionAsked: Flow<Boolean> =
        dataStore.data.map { preferences -> preferences[NOTIFICATION_PERMISSION_ASKED] ?: false }

    val notificationToggles: Flow<NotificationToggles> =
        dataStore.data.map { preferences ->
            NotificationToggles(
                desktop = preferences[NOTIFY_DESKTOP] ?: true,
                mail = preferences[NOTIFY_MAIL] ?: true,
                mentions = preferences[NOTIFY_MENTIONS] ?: true,
                research = preferences[NOTIFY_RESEARCH] ?: true,
                runs = preferences[NOTIFY_RUNS] ?: true,
                reminders = preferences[NOTIFY_REMINDERS] ?: true,
            )
        }

    /** The bottom bar's screens in order, by `BottomTab` name; null until the person changes them. */
    val bottomTabs: Flow<List<String>?> =
        dataStore.data.map { preferences -> preferences[BOTTOM_TABS]?.split(',') }

    suspend fun setBottomTabs(names: List<String>) {
        dataStore.edit { it[BOTTOM_TABS] = names.joinToString(",") }
    }

    suspend fun desktopToggles(pc: String): DesktopToggles {
        val preferences = dataStore.data.first()
        return DesktopToggles(
            letItDrive = pc in preferences[DESKTOP_DRIVE].orEmpty(),
            watch = pc in preferences[DESKTOP_WATCH].orEmpty(),
        )
    }

    suspend fun setDesktopLetItDrive(
        pc: String,
        on: Boolean,
    ) = setPc(DESKTOP_DRIVE, pc, on)

    suspend fun setDesktopWatch(
        pc: String,
        on: Boolean,
    ) = setPc(DESKTOP_WATCH, pc, on)

    private suspend fun setPc(
        key: Preferences.Key<Set<String>>,
        pc: String,
        on: Boolean,
    ) {
        dataStore.edit { preferences ->
            val pcs = preferences[key].orEmpty()
            preferences[key] = if (on) pcs + pc else pcs - pc
        }
    }

    suspend fun setServerUrl(url: String) {
        dataStore.edit { it[SERVER_URL] = url.trim() }
    }

    suspend fun setUsername(name: String) {
        dataStore.edit { it[USERNAME] = name.trim() }
    }

    suspend fun setAppLockEnabled(enabled: Boolean) {
        dataStore.edit { it[APP_LOCK] = enabled }
    }

    suspend fun setWidgetDetails(show: Boolean) {
        dataStore.edit { it[WIDGET_DETAILS] = show }
    }

    suspend fun setPollIntervalMinutes(minutes: Int) {
        dataStore.edit { it[POLL_INTERVAL] = minutes }
    }

    suspend fun setNotificationPermissionAsked(asked: Boolean) {
        dataStore.edit { it[NOTIFICATION_PERMISSION_ASKED] = asked }
    }

    suspend fun setNotificationToggles(toggles: NotificationToggles) {
        dataStore.edit { preferences ->
            preferences[NOTIFY_DESKTOP] = toggles.desktop
            preferences[NOTIFY_MAIL] = toggles.mail
            preferences[NOTIFY_MENTIONS] = toggles.mentions
            preferences[NOTIFY_RESEARCH] = toggles.research
            preferences[NOTIFY_RUNS] = toggles.runs
            preferences[NOTIFY_REMINDERS] = toggles.reminders
        }
    }

    companion object {
        const val DEFAULT_POLL_INTERVAL_MINUTES = 15
        const val DEFAULT_LOCATION_INTERVAL_MINUTES = 15

        private val SERVER_URL = stringPreferencesKey("server_url")
        private val USERNAME = stringPreferencesKey("username")
        private val DESKTOP_DRIVE = stringSetPreferencesKey("desktop_let_it_drive_pcs")
        private val DESKTOP_WATCH = stringSetPreferencesKey("desktop_watch_pcs")
        private val BOTTOM_TABS = stringPreferencesKey("bottom_tabs")
        private val APP_LOCK = booleanPreferencesKey("app_lock_enabled")
        private val WIDGET_DETAILS = booleanPreferencesKey("widget_details")
        private val POLL_INTERVAL = intPreferencesKey("poll_interval_minutes")
        private val NOTIFY_DESKTOP = booleanPreferencesKey("notify_desktop")
        private val NOTIFY_MAIL = booleanPreferencesKey("notify_mail")
        private val NOTIFY_MENTIONS = booleanPreferencesKey("notify_mentions")
        private val NOTIFY_RESEARCH = booleanPreferencesKey("notify_research")
        private val NOTIFY_RUNS = booleanPreferencesKey("notify_runs")
        private val NOTIFY_REMINDERS = booleanPreferencesKey("notify_reminders")
        private val LOCATION_SHARING = booleanPreferencesKey("location_sharing")
        private val LOCATION_SHARING_OWNER = stringPreferencesKey("location_sharing_owner")
        private val LOCATION_INTERVAL = intPreferencesKey("location_interval_minutes")
        private val NOTIFICATION_PERMISSION_ASKED = booleanPreferencesKey("notification_permission_asked")
    }
}
