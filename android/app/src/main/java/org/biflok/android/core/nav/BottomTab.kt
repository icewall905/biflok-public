package org.biflok.android.core.nav

import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Chat
import androidx.compose.material.icons.automirrored.outlined.Chat
import androidx.compose.material.icons.filled.CalendarMonth
import androidx.compose.material.icons.filled.Computer
import androidx.compose.material.icons.filled.Hub
import androidx.compose.material.icons.filled.Mail
import androidx.compose.material.icons.filled.MoreHoriz
import androidx.compose.material.icons.filled.PersonPinCircle
import androidx.compose.material.icons.filled.Today
import androidx.compose.material.icons.outlined.Bolt
import androidx.compose.material.icons.outlined.CalendarMonth
import androidx.compose.material.icons.outlined.Computer
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.Groups
import androidx.compose.material.icons.outlined.History
import androidx.compose.material.icons.outlined.Hub
import androidx.compose.material.icons.outlined.Mail
import androidx.compose.material.icons.outlined.MoreHoriz
import androidx.compose.material.icons.outlined.Notifications
import androidx.compose.material.icons.outlined.PersonPinCircle
import androidx.compose.material.icons.outlined.Pets
import androidx.compose.material.icons.outlined.Psychology
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material.icons.outlined.Today
import androidx.compose.ui.graphics.vector.ImageVector

/**
 * Every screen that can sit in the bottom bar. The ones that do not are listed under More, which is
 * always the bar's last item. The entry names are saved in the app's settings: do not rename them.
 */
enum class BottomTab(
    val label: String,
    val route: Any,
    val icon: ImageVector,
    val adminOnly: Boolean = false,
    /** Shown while the tab is open; the outlined [icon] otherwise. */
    val selectedIcon: ImageVector = icon,
) {
    Today("Today", TodayRoute, Icons.Outlined.Today, selectedIcon = Icons.Filled.Today),
    Chat("Chat", ChatRoute, Icons.AutoMirrored.Outlined.Chat, selectedIcon = Icons.AutoMirrored.Filled.Chat),
    Desktop("Desktop", DesktopRoute, Icons.Outlined.Computer, selectedIcon = Icons.Filled.Computer),
    Hive("Hive", HiveRoute, Icons.Outlined.Hub, selectedIcon = Icons.Filled.Hub),
    Turns("Turns", TurnsRoute, Icons.Outlined.History, adminOnly = true),
    Board("Board", BoardForumsRoute, Icons.Outlined.Forum),
    Research("Research", ResearchListRoute, Icons.Outlined.Science),
    Teams("Teams", TeamsRoute, Icons.Outlined.Groups),
    Automations("Automations", AutomationsRoute, Icons.Outlined.Bolt),

    // The page is named Mail (mail-client-plan 04 §4.6). The entry name stays MailTriage because
    // saved tab names persist it. The tab lands on the Mailbox screen: Mailbox is Mail's default
    // view, as on the web (/mail, 04 §4.1). The top tabs on the Mail screen — Mailbox · Postmaster ·
    // Activity · Sent · Settings — reach the overview, activity and settings screens, which stay;
    // Sent lands with MC-23.
    MailTriage("Mail", MailboxRoute, Icons.Outlined.Mail, selectedIcon = Icons.Filled.Mail),
    Calendar("Calendar", CalendarRoute, Icons.Outlined.CalendarMonth, selectedIcon = Icons.Filled.CalendarMonth),
    Pets("Pets", PetsRoute, Icons.Outlined.Pets),
    FindMy("Tracker", FindMyRoute, Icons.Outlined.PersonPinCircle, selectedIcon = Icons.Filled.PersonPinCircle),
    Reminders("Reminders", RemindersRoute, Icons.Outlined.Notifications),
    Memories("Memories", MemoriesRoute, Icons.Outlined.Psychology),
    Settings("Settings", SettingsRoute, Icons.Outlined.Settings),
    More("More", MoreRoute, Icons.Outlined.MoreHoriz, selectedIcon = Icons.Filled.MoreHoriz),
    ;

    companion object {
        /** Beside More, so the bar never holds more than five items. */
        const val MAX_CHOSEN = 4

        val DEFAULT = listOf(Today, Chat, Desktop, Hive)

        /** What this account may put in the bar. */
        fun available(isAdmin: Boolean): List<BottomTab> = entries.filter { it != More && (isAdmin || !it.adminOnly) }

        /** The saved names as tabs; unknown names are skipped, and nothing usable means [DEFAULT]. */
        fun fromNames(names: List<String>?): List<BottomTab> =
            names
                .orEmpty()
                .mapNotNull { name -> entries.firstOrNull { it.name == name && it != More } }
                .distinct()
                .take(MAX_CHOSEN)
                .ifEmpty { DEFAULT }
    }
}
