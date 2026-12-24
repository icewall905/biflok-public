package org.biflok.android.feature.widget

import android.appwidget.AppWidgetManager
import android.content.ComponentName
import android.content.Context
import androidx.glance.appwidget.updateAll
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.first
import org.biflok.android.BiflokApp

/**
 * Keeps the placed widgets current. The feed worker refreshes them on its own interval; a widget
 * just added, its refresh button, signing in and leaving the app ask for a refresh right away.
 * Kinds that are not on the home screen are never loaded.
 */
object WidgetRefresh {
    private const val WORK_NAME = "biflok_widget_refresh"
    internal const val KIND_KEY = "kind"

    /** Asks for a refresh of [kind], or of every placed widget, as soon as there is a network. */
    fun request(
        context: Context,
        kind: WidgetKind? = null,
    ) {
        if (kind == null && placedKinds(context).isEmpty()) return
        val work =
            OneTimeWorkRequestBuilder<WidgetRefreshWorker>()
                .setInputData(workDataOf(KIND_KEY to kind?.name))
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                .build()
        WorkManager
            .getInstance(context)
            .enqueueUniqueWork("${WORK_NAME}_${kind?.name ?: "all"}", ExistingWorkPolicy.KEEP, work)
    }

    /** Loads and redraws now. [only] limits it to one kind. */
    suspend fun run(
        context: Context,
        only: WidgetKind? = null,
    ) {
        val kinds = placedKinds(context).filter { only == null || it == only }
        val container = (context.applicationContext as? BiflokApp)?.container
        if (kinds.isEmpty() || container == null) return
        val store = WidgetStore.from(context)
        val session = store.currentSession()
        val client =
            runCatching { container.apiClientFor(container.appSettings.serverUrl.first()) }.getOrNull() ?: return
        if (container.cookieJar.loadForRequest(client.apiBaseUrl).isEmpty()) {
            store.signOut()
        } else {
            val loader = WidgetLoader(client)
            coroutineScope {
                kinds.map { kind -> async { store.save(kind, loader.load(kind, store.read(kind)), session) } }.awaitAll()
            }
        }
        // Also when nothing new came in: drawing again drops the events that are over.
        redraw(context, kinds)
    }

    suspend fun redraw(
        context: Context,
        kinds: List<WidgetKind> = placedKinds(context),
    ) = kinds.forEach { widgetFor(it).updateAll(context) }

    fun placedKinds(context: Context): List<WidgetKind> {
        val manager = AppWidgetManager.getInstance(context) ?: return emptyList()
        return WidgetKind.entries.filter { manager.getAppWidgetIds(ComponentName(context, receiverFor(it))).isNotEmpty() }
    }
}

class WidgetRefreshWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {
    override suspend fun doWork(): Result {
        val name = inputData.getString(WidgetRefresh.KIND_KEY)
        WidgetRefresh.run(applicationContext, WidgetKind.entries.firstOrNull { it.name == name })
        return Result.success()
    }
}
