package org.biflok.android.feature.today

import android.app.Application
import android.app.NotificationManager
import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import org.biflok.android.core.settings.NotificationToggles
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class FeedNotificationTest {
    private val togglesAll = NotificationToggles()

    private fun item(
        id: String = "research:42",
        kind: String = "research_done",
        title: String = "Research finished",
        body: String = "The report is ready.",
        at: String = "2026-12-16T14:29:00Z",
        link: String? = "biflok://research/42",
    ) = FeedItem(id, kind, title, body, at, link)

    @Test
    fun mapsEveryKindToItsChannelAndToggle() {
        assertEquals(FeedChannel.RESEARCH, FeedNotificationPlanner.channelFor("research_done"))
        assertEquals(FeedChannel.RESEARCH, FeedNotificationPlanner.channelFor("research_failed"))
        assertEquals(FeedChannel.MAIL, FeedNotificationPlanner.channelFor("mail_alert"))
        assertEquals(FeedChannel.MAIL, FeedNotificationPlanner.channelFor(" MAIL_ALERT "))
        assertEquals(FeedChannel.MENTIONS, FeedNotificationPlanner.channelFor("board_reply"))
        assertEquals(FeedChannel.MENTIONS, FeedNotificationPlanner.channelFor("board_message"))
        assertEquals(FeedChannel.RUNS, FeedNotificationPlanner.channelFor("team_run_done"))
        assertEquals(FeedChannel.RUNS, FeedNotificationPlanner.channelFor("automation_failed"))
        assertEquals(FeedChannel.REMINDERS, FeedNotificationPlanner.channelFor("reminder"))
        assertEquals(FeedChannel.REMINDERS, FeedNotificationPlanner.channelFor("digest"))
        assertEquals(null, FeedNotificationPlanner.channelFor("unknown_kind"))
    }

    @Test
    fun respectsEveryNotificationToggle() {
        val cases =
            listOf(
                Triple("research_done", FeedChannel.RESEARCH, { t: NotificationToggles -> t.copy(research = false) }),
                Triple("mail_alert", FeedChannel.MAIL, { t: NotificationToggles -> t.copy(mail = false) }),
                Triple("board_reply", FeedChannel.MENTIONS, { t: NotificationToggles -> t.copy(mentions = false) }),
                Triple("team_run_done", FeedChannel.RUNS, { t: NotificationToggles -> t.copy(runs = false) }),
                Triple("reminder", FeedChannel.REMINDERS, { t: NotificationToggles -> t.copy(reminders = false) }),
            )
        cases.forEach { (kind, _, togglesOff) ->
            val planned = FeedNotificationPlanner.plan(listOf(item(id = "id:$kind", kind = kind)), togglesOff(togglesAll))
            assertTrue("$kind should be suppressed", planned.isEmpty())
        }
        val all =
            cases.map { (kind, _, _) ->
                item(id = "id:$kind", kind = kind, link = null)
            }
        assertEquals(5, FeedNotificationPlanner.plan(all, togglesAll).size)
    }

    @Test
    fun mailAlertGatesOnMailToggleAndDefaultsOn() {
        val mail =
            item(
                id = "mail:42",
                kind = "mail_alert",
                title = "Mail from Ada",
                body = "The invoice needs your approval.",
                link = "biflok://mail-triage/items/42",
            )
        assertEquals(1, FeedNotificationPlanner.plan(listOf(mail), NotificationToggles()).size)
        assertEquals(1, FeedNotificationPlanner.plan(listOf(mail), NotificationToggles(mail = true)).size)
        assertTrue(FeedNotificationPlanner.plan(listOf(mail), NotificationToggles(mail = false)).isEmpty())
    }

    @Test
    fun plansMailAlertTitleBodyUriAndDedupesByItemId() {
        val mail =
            item(
                id = "mail:9001",
                kind = "mail_alert",
                title = "  Mail from   Ada  ",
                body = "  Invoice   ${"x".repeat(300)}  ",
                link = "biflok://mail-triage/items/9001",
            )
        val planned = FeedNotificationPlanner.plan(listOf(mail, mail), togglesAll).single()
        assertEquals("mail:9001", planned.itemId)
        assertEquals(FeedChannel.MAIL, planned.channel)
        assertEquals("Mail from Ada", planned.title)
        assertTrue(planned.body.startsWith("Invoice x"))
        assertTrue(planned.body.length <= FeedNotificationPlanner.MAX_BODY_CHARS)
        assertTrue(planned.body.endsWith("…"))
        assertEquals("biflok://mail-triage/items/9001", planned.uri)
    }

    @Test
    fun plansOneNotificationPerItemAndDedupesIds() {
        val items =
            listOf(
                item(id = "research:42", kind = "research_done"),
                item(id = "research:42", kind = "research_done"),
                item(id = "board:1", kind = "board_reply", link = null),
                item(id = "unknown:1", kind = "other"),
            )
        val planned = FeedNotificationPlanner.plan(items, togglesAll)
        assertEquals(listOf("research:42", "board:1"), planned.map { it.itemId })
        assertEquals(FeedChannel.RESEARCH, planned[0].channel)
        assertEquals(FeedChannel.MENTIONS, planned[1].channel)
    }

    @Test
    fun truncatesBodyToTwoHundredCharsAndKeepsPlainTitle() {
        val longBody = "a".repeat(400)
        val planned = FeedNotificationPlanner.plan(listOf(item(body = longBody)), togglesAll).single()
        assertTrue(planned.body.length <= FeedNotificationPlanner.MAX_BODY_CHARS)
        assertTrue(planned.body.endsWith("…"))
        assertEquals("Research finished", planned.title)
        assertEquals("biflok://research/42", planned.uri)
    }

    @Test
    fun deepLinksPreferServerLinkAndMapKindsOtherwise() {
        assertEquals(
            "biflok://research/42",
            FeedDeepLinks.uriFor(item(id = "research:42", kind = "research_done", link = "biflok://research/42")),
        )
        assertEquals(
            "biflok://research/99",
            FeedDeepLinks.uriFor(item(id = "research:99", kind = "research_failed", link = null)),
        )
        assertEquals(
            "biflok://board/thread/7",
            FeedDeepLinks.uriFor(item(id = "board:reply:7", kind = "board_reply", link = null)),
        )
        assertEquals(
            "biflok://team-run/9",
            FeedDeepLinks.uriFor(item(id = "team_run:9", kind = "team_run_done", link = null)),
        )
        assertEquals(
            "biflok://run/12",
            FeedDeepLinks.uriFor(item(id = "automation_run:12", kind = "automation_failed", link = null)),
        )
        assertEquals(
            "biflok://reminders",
            FeedDeepLinks.uriFor(item(id = "reminder:5", kind = "reminder", link = null)),
        )
        assertEquals(
            "biflok://today",
            FeedDeepLinks.uriFor(item(id = "digest:2026-12-16", kind = "digest", link = null)),
        )
        assertEquals(
            "biflok://mail-triage/items/9001",
            FeedDeepLinks.uriFor(
                item(id = "mail:9001", kind = "mail_alert", link = "biflok://mail-triage/items/9001"),
            ),
        )
        assertEquals(
            "biflok://mail-triage/items/9001",
            FeedDeepLinks.uriFor(item(id = "mail:9001", kind = "mail_alert", link = null)),
        )
        assertEquals(
            "biflok://mail-triage/items/a%20b",
            FeedDeepLinks.uriFor(item(id = "mail:a b", kind = "mail_alert", link = null)),
        )
        assertEquals(
            "biflok://mail-triage",
            FeedDeepLinks.uriFor(item(id = "mail:", kind = "mail_alert", link = null)),
        )
        assertEquals(
            "biflok://mail-triage/items/9001",
            FeedDeepLinks.uriFor(
                item(id = "mail:9001", kind = "mail_alert", link = "https://example.com/mail/9001"),
            ),
        )
        // A team-run notification always maps to the team-run route, even if the server sent a Hive run link.
        assertEquals(
            "biflok://team-run/9",
            FeedDeepLinks.uriFor(item(id = "team_run:9", kind = "team_run_done", link = "biflok://run/9")),
        )
        // A non-biflok link is ignored in favor of the mapped kind link.
        assertEquals(
            "biflok://team-run/9",
            FeedDeepLinks.uriFor(item(id = "team_run:9", kind = "team_run_done", link = "https://example.com/x")),
        )
    }

    @Test
    fun createsAllChannelsIdempotentlyWithDesktopHigh() {
        val app = ApplicationProvider.getApplicationContext<Application>()
        FeedNotificationChannels.ensureCreated(app)
        FeedNotificationChannels.ensureCreated(app)
        val manager = app.getSystemService(NotificationManager::class.java)
        assertEquals("mail", FeedChannel.MAIL.id)
        assertEquals("Mail", FeedChannel.MAIL.displayName)
        assertEquals("Important mail from Postmaster", FeedChannel.MAIL.description)
        assertEquals("mail", FeedNotificationChannels.CHANNEL_MAIL)
        assertFalse(FeedChannel.MAIL.highImportance)
        assertEquals(NotificationManager.IMPORTANCE_HIGH, manager.getNotificationChannel("desktop").importance)
        assertEquals(NotificationManager.IMPORTANCE_DEFAULT, manager.getNotificationChannel("mail").importance)
        assertEquals("Mail", manager.getNotificationChannel("mail").name)
        assertEquals("Important mail from Postmaster", manager.getNotificationChannel("mail").description)
        assertEquals(NotificationManager.IMPORTANCE_DEFAULT, manager.getNotificationChannel("mentions").importance)
        assertEquals(NotificationManager.IMPORTANCE_DEFAULT, manager.getNotificationChannel("research").importance)
        assertEquals(NotificationManager.IMPORTANCE_DEFAULT, manager.getNotificationChannel("runs").importance)
        assertEquals(NotificationManager.IMPORTANCE_DEFAULT, manager.getNotificationChannel("reminders").importance)
    }

    @Test
    fun notifierPostsDeepLinkNotificationWhenPermitted() {
        val app = ApplicationProvider.getApplicationContext<Application>()
        val notifier = AndroidFeedNotifier(app) { true }
        assertTrue(notifier.isPermitted())
        val planned = FeedNotificationPlanner.plan(listOf(item(body = "Report ready")), togglesAll).single()

        assertTrue(notifier.notify(planned.itemId, planned))

        val shadowManager = Shadows.shadowOf(app.getSystemService(NotificationManager::class.java))
        val notification = shadowManager.getNotification(planned.itemId, AndroidFeedNotifier.notificationId(planned.itemId))
        assertNotNull(notification)
        assertEquals("research", notification.channelId)
        assertEquals("Research finished", notification.extras.getString("android.title"))
        assertEquals("Report ready", notification.extras.getString("android.text"))
        val pending = notification.contentIntent
        val savedIntent = Shadows.shadowOf(pending).savedIntent
        assertEquals(Intent.ACTION_VIEW, savedIntent.action)
        assertEquals("biflok://research/42", savedIntent.data.toString())
        assertEquals("org.biflok.android.MainActivity", savedIntent.component?.className)
    }

    @Test
    fun notifierSkipsWithoutCrashWhenPermissionMissing() {
        val app = ApplicationProvider.getApplicationContext<Application>()
        val notifier = AndroidFeedNotifier(app) { false }
        assertFalse(notifier.isPermitted())
        val planned = FeedNotificationPlanner.plan(listOf(item()), togglesAll).single()

        assertFalse(notifier.notify(planned.itemId, planned))

        val shadowManager = Shadows.shadowOf(app.getSystemService(NotificationManager::class.java))
        assertEquals(null, shadowManager.getNotification(planned.itemId, AndroidFeedNotifier.notificationId(planned.itemId)))
    }
}
