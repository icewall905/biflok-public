package org.biflok.android.core.nav

import org.biflok.android.feature.today.TodayQuickAction
import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.LocalDate

class DeepLinkRoutingTest {
    @Test
    fun mapsNotificationDeepLinkPatterns() {
        assertEquals(DesktopRemoteRoute("session-1"), deepLinkRouteFor("biflok://desktop/session-1"))
        assertEquals(BoardThreadRoute("7"), deepLinkRouteFor("biflok://board/thread/7"))
        assertEquals(BoardConversationRoute("3"), deepLinkRouteFor("biflok://board/messages/3"))
        assertEquals(BoardMessagesRoute(), deepLinkRouteFor("biflok://board/messages"))
        assertEquals(ResearchReportRoute("42"), deepLinkRouteFor("biflok://research/42"))
        assertEquals(RunDetailRoute("99"), deepLinkRouteFor("biflok://run/99"))
        assertEquals(TeamRunRoute("9"), deepLinkRouteFor("biflok://team-run/9"))
        assertEquals(RemindersRoute, deepLinkRouteFor("biflok://reminders"))
        assertEquals(TodayRoute, deepLinkRouteFor("biflok://today"))
        assertEquals(HealthRoute, deepLinkRouteFor("biflok://health"))
        assertEquals(MailTriageItemRoute(42), deepLinkRouteFor("biflok://mail-triage/items/42"))
        assertEquals(MailTriageSettingsRoute(), deepLinkRouteFor("biflok://mail-triage/settings"))
        assertEquals(MailTriageRoute, deepLinkRouteFor("biflok://mail-triage"))
    }

    @Test
    fun mapsWidgetLinks() {
        assertEquals(MailboxRoute, deepLinkRouteFor("biflok://mail"))
        assertEquals(MailMessageRoute(2, 9, "Work/New mail"), deepLinkRouteFor("biflok://mail/2/Work%2FNew%20mail/9"))
        assertEquals(MailboxRoute, deepLinkRouteFor("biflok://mail/2/INBOX/x"))
        assertEquals(ChatRoute, deepLinkRouteFor("biflok://chat"))
        assertEquals(HiveRoute, deepLinkRouteFor("biflok://hive"))
        assertEquals(BeeDetailRoute("scout"), deepLinkRouteFor("biflok://bee/scout"))
        assertEquals(MemoriesRoute, deepLinkRouteFor("biflok://memories"))
        assertEquals(CalendarRoute, deepLinkRouteFor("biflok://calendar/2026-12-24"))
        assertEquals(LocalDate.of(2026, 12, 24), calendarDayIn("biflok://calendar/2026-12-24"))
        assertEquals(null, calendarDayIn("biflok://calendar/settings"))
        assertEquals(RemindersRoute, deepLinkRouteFor("biflok://new/reminder"))
        assertEquals(MemoriesRoute, deepLinkRouteFor("biflok://new/memory"))
        assertEquals(ResearchListRoute, deepLinkRouteFor("biflok://new/research"))
        assertEquals(TodayRoute, deepLinkRouteFor("biflok://new/other"))
        assertEquals(TodayQuickAction.Remind, newSheetIn("biflok://new/reminder"))
        assertEquals(null, newSheetIn("biflok://reminders"))
    }

    @Test
    fun mapsBareFeatureDeepLinks() {
        assertEquals(BoardForumsRoute, deepLinkRouteFor("biflok://board"))
        assertEquals(ResearchListRoute, deepLinkRouteFor("biflok://research"))
        assertEquals(DesktopRoute, deepLinkRouteFor("biflok://desktop"))
    }

    @Test
    fun decodesEscapedIdsAndIgnoresQueryOrFragment() {
        assertEquals(ResearchReportRoute("a b"), deepLinkRouteFor("biflok://research/a%20b?x=1#top"))
        assertEquals(BoardThreadRoute("12"), deepLinkRouteFor("biflok://board/thread/12#post-9"))
    }

    @Test
    fun unknownMalformedAndExternalUrisFallBackToToday() {
        assertEquals(TodayRoute, deepLinkRouteFor(null))
        assertEquals(TodayRoute, deepLinkRouteFor(""))
        assertEquals(TodayRoute, deepLinkRouteFor("   "))
        assertEquals(TodayRoute, deepLinkRouteFor("biflok://unknown/1"))
        assertEquals(TodayRoute, deepLinkRouteFor("biflok://"))
        assertEquals(TodayRoute, deepLinkRouteFor("https://biflok.example/research/42"))
        assertEquals(TodayRoute, deepLinkRouteFor("biflok://board/thread"))
        assertEquals(TodayRoute, deepLinkRouteFor("biflok://run"))
        assertEquals(TodayRoute, deepLinkRouteFor("biflok://team-run"))
    }
}
