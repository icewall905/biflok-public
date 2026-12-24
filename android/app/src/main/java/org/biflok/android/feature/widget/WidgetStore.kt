package org.biflok.android.feature.widget

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import org.biflok.android.core.json.BiflokJson
import java.util.concurrent.atomic.AtomicInteger

private val Context.widgetDataStore: DataStore<Preferences> by preferencesDataStore(name = "biflok_widgets")

/** The last snapshot of each widget, in the app's private storage and cleared with the session. */
class WidgetStore(
    private val dataStore: DataStore<Preferences>,
) {
    /** Counts sign-outs, so a load that began before one cannot save the old account's data after it. */
    private val session = AtomicInteger()

    fun currentSession(): Int = session.get()

    fun snapshot(kind: WidgetKind): Flow<WidgetSnapshot?> =
        dataStore.data
            .map { it[key(kind)] }
            .distinctUntilChanged()
            .map(::decode)

    suspend fun read(kind: WidgetKind): WidgetSnapshot? = snapshot(kind).first()

    suspend fun save(
        kind: WidgetKind,
        snapshot: WidgetSnapshot,
        loadedIn: Int = currentSession(),
    ) {
        dataStore.edit { preferences ->
            if (loadedIn == session.get()) {
                preferences[key(kind)] = BiflokJson.encodeToString(WidgetSnapshot.serializer(), snapshot)
            }
        }
    }

    suspend fun signOut() {
        session.incrementAndGet()
        val signedOut = BiflokJson.encodeToString(WidgetSnapshot.serializer(), WidgetSnapshot(signedOut = true))
        dataStore.edit { preferences -> WidgetKind.entries.forEach { preferences[key(it)] = signedOut } }
    }

    private fun decode(raw: String?): WidgetSnapshot? =
        raw?.let { runCatching { BiflokJson.decodeFromString(WidgetSnapshot.serializer(), it) }.getOrNull() }

    private fun key(kind: WidgetKind) = stringPreferencesKey("snapshot_${kind.name}")

    companion object {
        @Volatile
        private var instance: WidgetStore? = null

        fun from(context: Context): WidgetStore =
            instance ?: synchronized(this) {
                instance ?: WidgetStore(context.applicationContext.widgetDataStore).also { instance = it }
            }
    }
}
