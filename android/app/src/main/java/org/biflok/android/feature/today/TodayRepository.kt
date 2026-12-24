package org.biflok.android.feature.today

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.first
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.settings.AppSettings
import org.biflok.android.core.ui.parseServerInstant
import org.biflok.android.feature.auth.ROLE_ADMIN
import java.time.Instant

data class TodayData(
    val overview: Outcome<MeOverviewDto>,
    val reminders: Outcome<List<UpcomingReminder>>,
    val desktop: Outcome<List<DesktopSessionDto>>,
    val hive: Outcome<HiveSummary>,
    val feed: Outcome<List<FeedItem>>,
)

interface TodayDataSource {
    suspend fun load(role: String?): TodayData
}

/** Loads every Today card independently so one failing endpoint leaves the other cards usable. */
class TodayRepository(
    private val clientFor: suspend () -> ApiClient,
    private val feedSource: FeedSource,
    private val now: () -> Instant = { Instant.now() },
) : TodayDataSource {
    override suspend fun load(role: String?): TodayData {
        val client =
            try {
                clientFor()
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                val failure = Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
                return TodayData(
                    overview = failure,
                    reminders = failure,
                    desktop = failure,
                    hive = failure,
                    feed = feedSource.latest(),
                )
            }
        val api = client.create(TodayApi::class.java)
        val overview = client.outcome { api.overview() }
        val reminders =
            when (val jobs = client.outcome { api.jobs() }) {
                is Outcome.Err -> jobs
                is Outcome.Ok -> Outcome.Ok(upcomingReminders(jobs.value, now()))
            }
        val desktop = client.outcome { parseDesktopSessions(api.desktopSessions()) }
        val hive =
            when (
                val result =
                    client.outcome {
                        if (role.equals(ROLE_ADMIN, ignoreCase = true)) {
                            api.hiveLive()
                        } else {
                            api.hiveOverview()
                        }
                    }
            ) {
                is Outcome.Err -> result
                is Outcome.Ok -> Outcome.Ok(result.value.toSummary())
            }
        val feed = feedSource.latest()
        return TodayData(
            overview = overview,
            reminders = reminders,
            desktop = desktop,
            hive = hive,
            feed = feed,
        )
    }

    companion object {
        const val MAX_REMINDERS = 5

        fun upcomingReminders(
            jobs: List<JobDto>,
            now: Instant = Instant.now(),
        ): List<UpcomingReminder> =
            jobs
                .mapNotNull { job ->
                    if (!job.kind.equals("reminder", ignoreCase = true) ||
                        job.status.lowercase() !in setOf("queued", "leased")
                    ) {
                        return@mapNotNull null
                    }
                    val dueInstant = parseServerInstant(job.dueAt.orEmpty()) ?: return@mapNotNull null
                    if (dueInstant.isBefore(now)) return@mapNotNull null
                    dueInstant to
                        UpcomingReminder(
                            id = job.id,
                            message = job.message,
                            dueAt = job.dueAt.orEmpty(),
                        )
                }.sortedWith(compareBy<Pair<Instant, UpcomingReminder>> { it.first }.thenBy { it.second.id })
                .take(MAX_REMINDERS)
                .map { it.second }

        fun create(
            settings: AppSettings,
            apiClientFor: (String) -> ApiClient,
            feedRepository: FeedRepository,
        ): TodayRepository =
            TodayRepository(
                clientFor = { apiClientFor(settings.serverUrl.first()) },
                feedSource = feedRepository,
            )
    }
}
