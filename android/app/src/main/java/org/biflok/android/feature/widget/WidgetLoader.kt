package org.biflok.android.feature.widget

import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import org.biflok.android.feature.calendar.CalendarApi
import org.biflok.android.feature.health.HealthApi
import org.biflok.android.feature.mailtriage.MailTriageApi
import org.biflok.android.feature.me.MeApi
import org.biflok.android.feature.messages.MessagesApi
import org.biflok.android.feature.today.OverviewBoardApi
import org.biflok.android.feature.today.TodayApi
import org.biflok.android.feature.today.latestImportant
import org.biflok.android.feature.today.parseDesktopSessions
import org.biflok.android.feature.today.placeMail
import java.time.Instant
import java.time.ZoneOffset

/** Loads one widget's snapshot; each widget only calls the endpoints it shows. */
class WidgetLoader(
    private val client: ApiClient,
    private val now: () -> Instant = Instant::now,
) {
    /** The new snapshot, or [old] with the reason it could not be refreshed. */
    suspend fun load(
        kind: WidgetKind,
        old: WidgetSnapshot?,
    ): WidgetSnapshot =
        when (val outcome = fetch(kind)) {
            is Outcome.Ok -> outcome.value.copy(updatedAt = now().toEpochMilli())
            is Outcome.Err ->
                when (val error = outcome.error) {
                    ApiError.Unauthorized -> WidgetSnapshot(signedOut = true)
                    is ApiError.Forbidden, ApiError.NotFound -> WidgetSnapshot(problem = "Not available for your account.")
                    else -> (old?.takeIf { !it.signedOut } ?: WidgetSnapshot()).copy(problem = error.displayMessage)
                }
        }

    private suspend fun fetch(kind: WidgetKind): Outcome<WidgetSnapshot> =
        when (kind) {
            WidgetKind.Overview -> overview()
            WidgetKind.Mail -> mail()
            WidgetKind.ImportantMail -> importantMail()
            WidgetKind.Calendar -> calendar()
            WidgetKind.Reminders -> reminders()
            WidgetKind.Messages ->
                client.outcome { messagesSnapshot(client.create(MessagesApi::class.java).conversations(), now()) }
            WidgetKind.Hive -> client.outcome { hiveSnapshot(client.create(OverviewBoardApi::class.java).bees().bees) }
            WidgetKind.Research -> research()
            WidgetKind.Health -> client.outcome { healthSnapshot(client.create(HealthApi::class.java).overview()) }
            WidgetKind.Desktop ->
                client.outcome { desktopSnapshot(parseDesktopSessions(client.create(TodayApi::class.java).desktopSessions())) }
        }

    private suspend fun overview(): Outcome<WidgetSnapshot> =
        coroutineScope {
            val mail = async { importantCount() }
            val messages = async { client.outcome { client.create(MessagesApi::class.java).conversations().unread }.orNull() }
            client.outcome { client.create(TodayApi::class.java).overview() }.map {
                overviewSnapshot(it, mail.await(), messages.await(), now())
            }
        }

    /** Important mail in the last 24 hours; null when no mailbox is watched. */
    private suspend fun importantCount(): Int? =
        client
            .outcome { client.create(MailTriageApi::class.java).overview(range = "24h") }
            .orNull()
            ?.takeIf { it.profiles.isNotEmpty() }
            ?.totals
            ?.important

    private suspend fun mail(): Outcome<WidgetSnapshot> =
        coroutineScope {
            val api = client.create(MailTriageApi::class.java)
            when (val accounts = client.outcome { api.mailAccounts() }) {
                is Outcome.Err -> accounts
                is Outcome.Ok -> {
                    val inboxes =
                        accounts.value
                            .map { account ->
                                async { account.id to client.outcome { api.mailMessages(account.id, limit = MAIL_LIMIT).messages } }
                            }.awaitAll()
                    val read = inboxes.mapNotNull { (id, inbox) -> inbox.orNull()?.let { id to it } }.toMap()
                    // One broken mailbox does not hide the others; when none answers, say why.
                    val failure = inboxes.firstNotNullOfOrNull { it.second as? Outcome.Err }
                    when {
                        accounts.value.isEmpty() -> Outcome.Ok(WidgetSnapshot(problem = "No mail account is connected."))
                        read.isEmpty() && failure != null -> failure
                        else -> Outcome.Ok(mailSnapshot(read, now()))
                    }
                }
            }
        }

    private suspend fun importantMail(): Outcome<WidgetSnapshot> =
        coroutineScope {
            val api = client.create(MailTriageApi::class.java)
            // Mail raised to important because Postmaster was unsure has a decision of its own.
            val upgraded = async { client.outcome { api.items(decision = "upgraded", limit = MAIL_LIMIT).items }.orNull() }
            val profiles = async { client.outcome { api.listProfiles() }.orNull() }
            val count = async { importantCount() }
            client.outcome { api.items(decision = "important", limit = MAIL_LIMIT).items }.map { important ->
                val places = profiles.await().orEmpty()
                val items = latestImportant(important + upgraded.await().orEmpty(), MAIL_LIMIT)
                importantMailSnapshot(items.map { placeMail(it, places) }, count.await(), now())
            }
        }

    private suspend fun calendar(): Outcome<WidgetSnapshot> {
        // One day either side: the person's timezone comes with the answer.
        val day = now().atZone(ZoneOffset.UTC).toLocalDate()
        return client.outcome {
            val page =
                client
                    .create(CalendarApi::class.java)
                    .events(day.minusDays(1).toString(), day.plusDays(CALENDAR_LOOKAHEAD_DAYS).toString())
            calendarSnapshot(page, now())
        }
    }

    private suspend fun reminders(): Outcome<WidgetSnapshot> =
        coroutineScope {
            val schedules = async { client.outcome { client.create(MeApi::class.java).schedules() } }
            val jobs = client.outcome { client.create(TodayApi::class.java).jobs() }
            when (val planned = schedules.await()) {
                is Outcome.Err -> planned
                is Outcome.Ok -> jobs.map { remindersSnapshot(it, planned.value, now()) }
            }
        }

    /** Research and team runs are separate rights; either alone is enough for the widget. */
    private suspend fun research(): Outcome<WidgetSnapshot> =
        coroutineScope {
            val api = client.create(OverviewBoardApi::class.java)
            val teams = async { client.outcome { api.teamRuns(LIST_LIMIT).runs } }
            val reports = client.outcome { api.research(LIST_LIMIT).reports }
            val runs = teams.await()
            if (reports is Outcome.Err && runs is Outcome.Err) {
                reports
            } else {
                Outcome.Ok(researchSnapshot(reports.orNull().orEmpty(), runs.orNull().orEmpty(), now()))
            }
        }

    private fun <T> Outcome<T>.orNull(): T? = (this as? Outcome.Ok)?.value

    private inline fun <T, R> Outcome<T>.map(change: (T) -> R): Outcome<R> =
        when (this) {
            is Outcome.Ok -> Outcome.Ok(change(value))
            is Outcome.Err -> this
        }

    private companion object {
        const val MAIL_LIMIT = 12
        const val LIST_LIMIT = 6
        const val CALENDAR_LOOKAHEAD_DAYS = 9L
    }
}
