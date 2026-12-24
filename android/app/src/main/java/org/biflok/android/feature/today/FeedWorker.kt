package org.biflok.android.feature.today

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ListenableWorker
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.flow.first
import org.biflok.android.BiflokApp
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.settings.AppSettings
import org.biflok.android.feature.widget.WidgetRefresh
import java.util.concurrent.TimeUnit

data class FeedPollRunResult(
    val success: Boolean,
    val retry: Boolean,
    val planned: Int,
    val posted: Int,
    val permissionMissing: Boolean,
    val error: ApiError? = null,
)

/** The worker's unit-testable body: poll new feed items and post one notification per item. */
object FeedPollRunner {
    suspend fun poll(
        feedRepository: FeedRepository,
        settings: AppSettings,
        notifier: FeedNotifier,
    ): FeedPollRunResult {
        val toggles = settings.notificationToggles.first()
        return when (val outcome = feedRepository.pollNew()) {
            is Outcome.Err -> {
                val retry =
                    when (outcome.error) {
                        ApiError.Unauthorized -> false
                        else -> true
                    }
                FeedPollRunResult(
                    success = false,
                    retry = retry,
                    planned = 0,
                    posted = 0,
                    permissionMissing = false,
                    error = outcome.error,
                )
            }
            is Outcome.Ok -> {
                val planned = FeedNotificationPlanner.plan(outcome.value.newItems, toggles)
                val permitted = notifier.isPermitted()
                val posted =
                    if (permitted) {
                        planned.count { notification ->
                            notifier.notify(notification.itemId, notification)
                        }
                    } else {
                        0
                    }
                FeedPollRunResult(
                    success = true,
                    retry = false,
                    planned = planned.size,
                    posted = posted,
                    permissionMissing = !permitted,
                )
            }
        }
    }

    suspend fun run(context: Context): ListenableWorker.Result {
        val app =
            context.applicationContext as? BiflokApp
                ?: return ListenableWorker.Result.success()
        val container = app.container
        val settings = container.appSettings
        val serverUrl = settings.serverUrl.first()
        val apiClient =
            runCatching { container.apiClientFor(serverUrl) }.getOrNull()
                ?: return ListenableWorker.Result.success()
        // No session cookie: sign-in hasn't happened or the session was cleared; nothing to poll.
        if (container.cookieJar.loadForRequest(apiClient.apiBaseUrl).isEmpty()) {
            return ListenableWorker.Result.success()
        }
        val repository =
            FeedRepository(
                clientFor = { apiClient },
                cursorStore = FeedCursorStore.from(context),
            )
        val result = poll(repository, settings, AndroidFeedNotifier(context))
        return when {
            result.success -> ListenableWorker.Result.success()
            result.retry -> ListenableWorker.Result.retry()
            else -> ListenableWorker.Result.success()
        }
    }
}

/** Periodic WorkManager poll of `GET /admin/api/me/feed` (D8: no Firebase / Play Services). */
class FeedWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {
    override suspend fun doWork(): Result {
        val result = FeedPollRunner.run(applicationContext)
        WidgetRefresh.run(applicationContext)
        return result
    }

    companion object {
        const val UNIQUE_WORK_NAME = "biflok_feed_poll"
        const val TAG = "biflok_feed"
        const val MIN_INTERVAL_MINUTES = 15
        const val MID_INTERVAL_MINUTES = 30
        const val MAX_INTERVAL_MINUTES = 60

        /** AppSettings offers 15/30/60; clamp anything else into the nearest of those values. */
        fun normalizeIntervalMinutes(minutes: Int): Int =
            when {
                minutes >= MAX_INTERVAL_MINUTES -> MAX_INTERVAL_MINUTES
                minutes >= MID_INTERVAL_MINUTES -> MID_INTERVAL_MINUTES
                else -> MIN_INTERVAL_MINUTES
            }

        fun schedule(
            context: Context,
            intervalMinutes: Int,
        ) {
            val interval = normalizeIntervalMinutes(intervalMinutes)
            val request =
                PeriodicWorkRequestBuilder<FeedWorker>(interval.toLong(), TimeUnit.MINUTES)
                    .setConstraints(
                        Constraints
                            .Builder()
                            .setRequiredNetworkType(NetworkType.CONNECTED)
                            .build(),
                    ).setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES)
                    .addTag(TAG)
                    .build()
            WorkManager
                .getInstance(context)
                .enqueueUniquePeriodicWork(UNIQUE_WORK_NAME, ExistingPeriodicWorkPolicy.UPDATE, request)
        }

        fun cancel(context: Context) {
            WorkManager.getInstance(context).cancelUniqueWork(UNIQUE_WORK_NAME)
        }
    }
}
