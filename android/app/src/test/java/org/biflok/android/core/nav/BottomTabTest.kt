package org.biflok.android.core.nav

import org.junit.Assert.assertEquals
import org.junit.Test

/** The bottom tab labels and the saved entry names (MC-21 renames the mail page to Mail). */
class BottomTabTest {
    @Test
    fun mailTabLabelIsMail() {
        // mail-client-plan/04 §4.6: the bottom tab and the screen titles are named Mail.
        assertEquals("Mail", BottomTab.MailTriage.label)
    }

    @Test
    fun theSavedEntryNameSurvivesTheRename() {
        // Entry names are persisted in the app's settings, so the rename touches the label only.
        assertEquals("MailTriage", BottomTab.MailTriage.name)
        assertEquals(listOf(BottomTab.MailTriage), BottomTab.fromNames(listOf("MailTriage")))
    }

    @Test
    fun theMailTabLandsOnTheMailbox() {
        // 04 §4.1/§4.6: Mailbox is Mail's default view, as on the web (/mail) — the bottom tab
        // binds the mailbox route; the overview stays reachable from the Postmaster top tab.
        assertEquals(MailboxRoute, BottomTab.MailTriage.route)
    }
}
