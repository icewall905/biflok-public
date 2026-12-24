package org.biflok.android.feature.widget

import org.biflok.android.feature.calendar.CalendarEventDto
import org.biflok.android.feature.calendar.CalendarInfoDto
import org.biflok.android.feature.calendar.EventsPageDto
import org.biflok.android.feature.hive.HiveBee
import org.biflok.android.feature.mailtriage.MailMessageSummaryDto
import org.biflok.android.feature.me.MeScheduleDto
import org.biflok.android.feature.today.JobDto
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant
import java.time.ZoneId

class WidgetContentTest {
    private val zone = ZoneId.of("Europe/Copenhagen")
    private val now = Instant.parse("2026-12-22T11:00:00Z") // 12:00 in Copenhagen

    @Test
    fun inboxesAreMergedNewestFirstAndLinkToTheMessage() {
        val snapshot =
            mailSnapshot(
                mapOf(
                    1L to listOf(MailMessageSummaryDto(uid = 5, folder = "INBOX", date = "2026-12-21T08:00:00Z", fromName = "Old")),
                    2L to
                        listOf(
                            MailMessageSummaryDto(
                                uid = 9,
                                folder = "Work/New mail",
                                date = "2026-12-22T08:05:00Z",
                                fromAddr = "a@b.dk",
                                unread = true,
                            ),
                        ),
                ),
                now,
                zone,
            )
        assertEquals("1 unread", snapshot.headline)
        assertEquals(listOf("a@b.dk", "Old"), snapshot.rows.map { it.title })
        assertEquals(listOf("09:05", "Mon 21 Dec"), snapshot.rows.map { it.trailing })
        assertEquals("biflok://mail/2/Work%2FNew%20mail/9", snapshot.rows[0].link)
        assertTrue(snapshot.rows[0].strong)
    }

    @Test
    fun eventsLeaveTheCalendarWhenTheyEndWithoutANewLoad() {
        val page =
            EventsPageDto(
                timezone = zone.id,
                events =
                    listOf(
                        CalendarEventDto(summary = "Over", start = "2026-12-22T09:00:00+01:00", end = "2026-12-22T10:00:00+01:00"),
                        CalendarEventDto(summary = "Lunch", start = "2026-12-22T12:30:00+01:00", end = "2026-12-22T13:00:00+01:00"),
                        CalendarEventDto(summary = "Trip", start = "2026-12-22", end = "2026-12-24", allDay = true),
                    ),
            )
        val snapshot = calendarSnapshot(page, now)
        val view = widgetView(WidgetKind.Calendar, snapshot, true, now)
        assertEquals("2 today", view.headline)
        assertEquals(listOf("Today", "Trip", "Lunch"), view.lines.map(::lineText))

        val later = widgetView(WidgetKind.Calendar, snapshot, true, Instant.parse("2026-12-22T12:00:00Z"))
        assertEquals("1 today", later.headline)
        assertEquals(listOf("Today", "Trip"), later.lines.map(::lineText))

        val nextDay = widgetView(WidgetKind.Calendar, snapshot, true, Instant.parse("2026-12-23T07:00:00Z"))
        assertEquals(listOf("Today", "Trip"), nextDay.lines.map(::lineText))
        assertEquals(WidgetKind.Calendar.empty, widgetView(WidgetKind.Calendar, snapshot, true, now.plusSeconds(864_000)).note)
    }

    @Test
    fun longEventsDoNotHideTheOtherShownCalendars() {
        val home = CalendarInfoDto(url = "https://dav/home/", name = "Home", color = "#0082c9", default = true)
        val work = CalendarInfoDto(url = "https://dav/work/", name = "Work", color = "#aa3300")
        val long =
            (1..8).map {
                CalendarEventDto(
                    uid = "h$it",
                    summary = "Long $it",
                    start = "2026-12-20",
                    end = "2027-01-04",
                    allDay = true,
                    calendar = home.url,
                )
            }
        val meeting =
            CalendarEventDto(
                uid = "w",
                summary = "Meeting",
                start = "2026-12-27T09:00:00+01:00",
                end = "2026-12-27T10:00:00+01:00",
                location = "Room 4",
                calendar = work.url,
            )
        // The same invitation in a second calendar is still shown for that calendar.
        val copy = meeting.copy(calendar = home.url)
        val page = EventsPageDto(timezone = zone.id, events = long + meeting + copy, calendars = listOf(home, work))
        val view = widgetView(WidgetKind.Calendar, calendarSnapshot(page, now), true, now)
        val rows = view.lines.filterIsInstance<WidgetLine.Item>().map { it.row }
        assertEquals("8 today", view.headline)
        assertEquals((1..8).map { "Long $it" } + listOf("Meeting", "Meeting"), rows.map { it.title })
        assertEquals("Home", rows[0].detail)
        assertEquals(0xFF0082C9L, rows[0].color)
        assertEquals("Work, Room 4", rows[8].detail)
        assertEquals(0xFFAA3300L, rows[8].color)
    }

    @Test
    fun remindersJoinQueuedAndScheduledOnes() {
        val snapshot =
            remindersSnapshot(
                listOf(JobDto(1, "reminder", "Call mum", "queued", "2026-12-22T15:00:00Z")),
                listOf(
                    MeScheduleDto(1, "reminder", message = "Bins", rrule = "FREQ=WEEKLY", nextRunAt = "2026-12-23T06:00:00Z"),
                    MeScheduleDto(2, "reminder", message = "Call mum", nextRunAt = "2026-12-22T15:00:00Z"),
                    MeScheduleDto(3, "reminder", message = "Off", nextRunAt = "2026-12-23T06:00:00Z", enabled = false),
                    MeScheduleDto(4, "reminder", message = "Bee", nextRunAt = "2026-12-23T06:00:00Z", calendarManaged = true),
                    MeScheduleDto(5, "prompt", message = "Other", nextRunAt = "2026-12-23T06:00:00Z"),
                ),
                now,
                zone,
            )
        assertEquals(listOf("Call mum", "Bins"), snapshot.rows.map { it.title })
        assertEquals(listOf("16:00", "07:00"), snapshot.rows.map { it.trailing })
        assertEquals("Repeats", snapshot.rows[1].detail)
    }

    @Test
    fun hiddenDetailsKeepOnlyCounts() {
        val hive = hiveSnapshot(listOf(HiveBee("a", "Ada", state = "needs_you", text = "secret"), HiveBee("b", state = "idle")))
        val view = widgetView(WidgetKind.Hive, hive, false, now)
        assertEquals("1 needs you", view.headline)
        assertTrue(view.lines.isEmpty())
        assertEquals(HIDDEN_NOTE, view.note)

        val health = WidgetSnapshot(stats = listOf(WidgetStat("80 kg", "Weight")))
        assertTrue(widgetView(WidgetKind.Health, health, false, now).stats.isEmpty())
        assertEquals(1, widgetView(WidgetKind.Health, health, true, now).stats.size)
        assertNull(widgetView(WidgetKind.Health, health, true, now).note)
    }

    @Test
    fun signedOutAndNotLoadedYetSaySo() {
        assertEquals(LOADING_NOTE, widgetView(WidgetKind.Mail, null, true, now).note)
        assertEquals(SIGNED_OUT_NOTE, widgetView(WidgetKind.Mail, WidgetSnapshot(signedOut = true), true, now).note)
    }

    private fun lineText(line: WidgetLine) =
        when (line) {
            is WidgetLine.Heading -> line.text
            is WidgetLine.Item -> line.row.title
        }
}
