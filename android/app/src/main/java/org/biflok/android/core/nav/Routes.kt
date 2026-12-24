package org.biflok.android.core.nav

import kotlinx.serialization.Serializable
import org.biflok.android.feature.today.TodayQuickAction
import java.time.LocalDate

/** Deep-link URI patterns used by notifications and Android intents. */
object DeepLinkPatterns {
    const val DESKTOP_SESSION = "biflok://desktop/{session}"
    const val BOARD_THREAD = "biflok://board/thread/{id}"
    const val BOARD_CONVERSATION = "biflok://board/messages/{id}"
    const val RESEARCH_REPORT = "biflok://research/{id}"
    const val RUN_DETAIL = "biflok://run/{id}"
    const val TEAM_RUN = "biflok://team-run/{id}"
    const val MAIL_TRIAGE_ITEM = "biflok://mail-triage/items/{id}"
    const val HEALTH = "biflok://health"
    const val CALENDAR = "biflok://calendar"
}

// Bottom bar tabs.
@Serializable
data object TodayRoute

@Serializable
data object ChatRoute

@Serializable
data object DesktopRoute

@Serializable
data object HiveRoute

@Serializable
data object MoreRoute

// Feature routes. Each feature ticket extends its own region in BiflokNavHost.kt.
@Serializable
data object SignInRoute

@Serializable
data class DesktopRemoteRoute(
    val session: String,
)

@Serializable
data object BoardForumsRoute

@Serializable
data class BoardThreadListRoute(
    val forum: String,
)

@Serializable
data class BoardThreadRoute(
    val id: String,
)

/** Private messages; [to] (`kind:ref`) opens the composer with that member chosen. */
@Serializable
data class BoardMessagesRoute(
    val to: String? = null,
)

@Serializable
data class BoardConversationRoute(
    val id: String,
)

@Serializable
data object ResearchListRoute

@Serializable
data class ResearchReportRoute(
    val id: String,
)

@Serializable
data object TeamsRoute

@Serializable
data class TeamDetailRoute(
    val id: String,
)

@Serializable
data class TeamRunRoute(
    val id: String,
)

@Serializable
data class BeeDetailRoute(
    val id: String,
)

@Serializable
data class RunDetailRoute(
    val id: String,
)

@Serializable
data object AutomationsRoute

@Serializable
data class AutomationDetailRoute(
    val ref: String,
)

@Serializable
data object MailTriageRoute

/** The mailbox: account + folder pickers and the paged message list (04 §4.6, MC-22). */
@Serializable
data object MailboxRoute

/**
 * One message of a mailbox (04 §4.6, MC-22). [folder] defaults to the inbox (02 §2.3); reading
 * the message never marks it read (PEEK) — only the explicit mark read/unread action does.
 */
@Serializable
data class MailMessageRoute(
    val accountId: Long,
    val uid: Long,
    val folder: String = "INBOX",
    /** The folder's SPECIAL-USE kind as the mailbox knew it, so the reader's actions fit it. */
    val folderKind: String? = null,
)

/**
 * The compose form (04 §4.3 / §4.6, MC-23). [kind] is reply|reply_all|forward|new; [uid] and
 * [folder] name the original for every kind but new. A reply's recipients are never part of the
 * route: the server chooses them (D4).
 */
@Serializable
data class MailComposeRoute(
    val accountId: Long,
    val kind: String,
    val uid: Long? = null,
    val folder: String? = null,
    /** Opened from "Generate reply": Postmaster drafts the text; Send then asks to confirm. */
    val generate: Boolean = false,
)

/** The Sent list (04 §4.4 / §4.6, MC-23). */
@Serializable
data object MailSentRoute

/**
 * The activity log. The filters are optional route values so a notification or later caller can
 * open it narrowed; the activity screen applies each set once.
 */
@Serializable
data class MailTriageActivityRoute(
    val decision: String? = null,
    val category: String? = null,
    val search: String? = null,
)

/** One item of the log (07 §7.5); the optional [profileId] keeps the settings target while browsing. */
@Serializable
data class MailTriageItemRoute(
    val id: Long,
    val profileId: Long? = null,
)

/** Settings of one profile; [profileId] null picks the first visible one. */
@Serializable
data class MailTriageSettingsRoute(
    val profileId: Long? = null,
)

/** The person's own calendar: agenda, day and month views and the calendar assistant. */
@Serializable
data object CalendarRoute

/** The calendar bee's morning note and event pings, and which calendars are shown. */
@Serializable
data object CalendarSettingsRoute

@Serializable
data object HealthRoute

@Serializable
data object HealthChatRoute

@Serializable
data object HealthEntriesRoute

@Serializable
data object HealthDataRoute

@Serializable
data object HealthRoutinesRoute

@Serializable
data object PetsRoute

@Serializable
data class PetDetailRoute(
    val id: String,
)

@Serializable
data object FindMyRoute

@Serializable
data object LocationSharingRoute

@Serializable
data object RemindersRoute

@Serializable
data object MemoriesRoute

@Serializable
data object ProfileRoute

/** Recent conversation turns of the whole household; admins only. */
@Serializable
data object TurnsRoute

@Serializable
data class TurnDetailRoute(
    val id: Long,
)

@Serializable
data object SettingsRoute

@Serializable
data object AboutRoute

/**
 * Maps a `biflok://` URI from a notification or intent to a navigation route.
 * Unknown hosts, malformed URIs and missing required ids fall back to [TodayRoute].
 */
fun deepLinkRouteFor(rawUri: String?): Any {
    val uri = rawUri?.trim().orEmpty()
    if (uri.isEmpty()) return TodayRoute
    if (!uri.startsWith("biflok://", ignoreCase = true)) return TodayRoute
    val rest = uri.substring("biflok://".length).substringBefore('#').substringBefore('?')
    val parts = rest.split('/').filter { it.isNotBlank() }
    val host = parts.firstOrNull()?.lowercase() ?: return TodayRoute
    val segments = parts.drop(1).map(::decodeDeepLinkSegment)
    return when (host) {
        "today" -> TodayRoute
        "chat" -> ChatRoute
        "hive" -> HiveRoute
        "bee" -> segments.firstOrNull()?.let(::BeeDetailRoute) ?: HiveRoute
        "memories" -> MemoriesRoute
        "new" ->
            when (newSheetIn(uri)) {
                TodayQuickAction.Remind -> RemindersRoute
                TodayQuickAction.Remember -> MemoriesRoute
                TodayQuickAction.Research -> ResearchListRoute
                else -> TodayRoute
            }
        "mail" -> {
            val accountId = segments.getOrNull(0)?.toLongOrNull()
            val folder = segments.getOrNull(1)
            val uid = segments.getOrNull(2)?.toLongOrNull()
            if (accountId != null && folder != null && uid != null) MailMessageRoute(accountId, uid, folder) else MailboxRoute
        }
        "health" -> HealthRoute
        "calendar" -> if (segments.firstOrNull()?.equals("settings", ignoreCase = true) == true) CalendarSettingsRoute else CalendarRoute
        "reminders" -> RemindersRoute
        "find" -> FindMyRoute
        "location" -> LocationSharingRoute
        "desktop" -> segments.firstOrNull()?.let(::DesktopRemoteRoute) ?: DesktopRoute
        "board" ->
            when {
                segments.isEmpty() -> BoardForumsRoute
                segments.firstOrNull()?.equals("thread", ignoreCase = true) == true ->
                    segments.getOrNull(1)?.takeIf { it.isNotBlank() }?.let(::BoardThreadRoute) ?: TodayRoute
                segments.firstOrNull()?.equals("messages", ignoreCase = true) == true ->
                    segments.getOrNull(1)?.takeIf { it.isNotBlank() }?.let(::BoardConversationRoute)
                        ?: BoardMessagesRoute()
                else -> TodayRoute
            }
        "research" -> segments.firstOrNull()?.let(::ResearchReportRoute) ?: ResearchListRoute
        "run" -> segments.firstOrNull()?.takeIf { it.isNotBlank() }?.let(::RunDetailRoute) ?: TodayRoute
        "team-run" -> segments.firstOrNull()?.takeIf { it.isNotBlank() }?.let(::TeamRunRoute) ?: TodayRoute
        "mail-triage" ->
            when {
                segments.firstOrNull()?.equals("items", ignoreCase = true) == true ->
                    segments.getOrNull(1)?.toLongOrNull()?.let { MailTriageItemRoute(it) } ?: MailTriageRoute
                segments.firstOrNull()?.equals("settings", ignoreCase = true) == true ->
                    segments.getOrNull(1)?.toLongOrNull()?.let { MailTriageSettingsRoute(it) } ?: MailTriageSettingsRoute()
                else -> MailTriageRoute
            }
        else -> TodayRoute
    }
}

/** The day in `biflok://calendar/<yyyy-mm-dd>`, or null. */
fun calendarDayIn(uri: String): LocalDate? = linkArgument(uri, "calendar")?.let { runCatching { LocalDate.parse(it) }.getOrNull() }

/** The sheet `biflok://new/<reminder|memory|research>` opens, or null. */
fun newSheetIn(uri: String): TodayQuickAction? =
    when (linkArgument(uri, "new")?.lowercase()) {
        "reminder" -> TodayQuickAction.Remind
        "memory" -> TodayQuickAction.Remember
        "research" -> TodayQuickAction.Research
        else -> null
    }

private fun linkArgument(
    uri: String,
    host: String,
): String? {
    val prefix = "biflok://$host/"
    val link = uri.trim()
    if (!link.startsWith(prefix, ignoreCase = true)) return null
    return link
        .substring(prefix.length)
        .substringBefore('#')
        .substringBefore('?')
        .trimEnd('/')
}

private fun decodeDeepLinkSegment(segment: String): String =
    runCatching { java.net.URLDecoder.decode(segment, Charsets.UTF_8.name()) }
        .getOrDefault(segment)
