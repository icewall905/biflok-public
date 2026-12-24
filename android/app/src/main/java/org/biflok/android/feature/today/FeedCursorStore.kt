package org.biflok.android.feature.today

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import androidx.datastore.preferences.preferencesDataStoreFile
import kotlinx.coroutines.flow.first

/**
 * Persists the feed cursor and the bounded set of already-seen item ids.
 * Uses a DataStore preferences file so both survive process restarts.
 */
class FeedCursorStore(
    private val dataStore: DataStore<Preferences>,
) {
    suspend fun readCursor(): String? = dataStore.data.first()[CURSOR]?.takeIf { it.isNotBlank() }

    suspend fun readSeenIds(): Set<String> = dataStore.data.first()[SEEN_IDS].orEmpty()

    suspend fun saveCursor(cursor: String?) {
        dataStore.edit { preferences ->
            if (cursor.isNullOrBlank()) {
                preferences.remove(CURSOR)
            } else {
                preferences[CURSOR] = cursor
            }
        }
    }

    suspend fun recordSeen(ids: Collection<String>) {
        val clean = ids.map { it.trim() }.filter { it.isNotEmpty() }
        if (clean.isEmpty()) return
        dataStore.edit { preferences ->
            val existing = preferences[SEEN_IDS].orEmpty()
            val merged = LinkedHashSet<String>(existing.size + clean.size)
            // Input is newest-first (server feed order); keep the newest ids when the set is full.
            clean.forEach { merged.add(it) }
            existing.forEach { merged.add(it) }
            preferences[SEEN_IDS] = bound(merged)
        }
    }

    suspend fun clear() {
        dataStore.edit { preferences ->
            preferences.remove(CURSOR)
            preferences.remove(SEEN_IDS)
        }
    }

    private fun bound(ids: Collection<String>): Set<String> {
        if (ids.size <= MAX_SEEN_IDS) return ids.toSet()
        return ids.take(MAX_SEEN_IDS).toSet()
    }

    companion object {
        private const val FILE_NAME = "biflok_feed"
        const val MAX_SEEN_IDS = 500

        private val CURSOR = stringPreferencesKey("feed_cursor")
        private val SEEN_IDS = stringSetPreferencesKey("feed_seen_ids")

        @Volatile
        private var appDataStore: DataStore<Preferences>? = null

        /** One DataStore instance per process for the app's feed file (DataStore forbids duplicates). */
        fun appDataStore(context: Context): DataStore<Preferences> {
            appDataStore?.let { return it }
            return synchronized(this) {
                appDataStore
                    ?: PreferenceDataStoreFactory
                        .create(
                            produceFile = { context.applicationContext.preferencesDataStoreFile(FILE_NAME) },
                        ).also { appDataStore = it }
            }
        }

        fun from(context: Context): FeedCursorStore = FeedCursorStore(appDataStore(context))
    }
}
