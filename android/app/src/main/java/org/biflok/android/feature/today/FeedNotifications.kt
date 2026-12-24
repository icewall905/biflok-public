package org.biflok.android.feature.today

import android.Manifest
import android.annotation.SuppressLint
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.core.net.toUri
import org.biflok.android.MainActivity
import org.biflok.android.R
import org.biflok.android.core.settings.NotificationToggles
import java.net.URLEncoder

/** Notification channels per 01 architecture: desktop is HIGH, the rest are DEFAULT. */
enum class FeedChannel(
    val id: String,
    val displayName: String,
    val description: String,
    val highImportance: Boolean,
) {
    DESKTOP("desktop", "Desktop", "Desktop Bee turns and confirmations", true),
    MAIL("mail", "Mail", "Important mail from Postmaster", false),
    MENTIONS("mentions", "Mentions", "Board replies, mentions and private messages", false),
    RESEARCH("research", "Research", "Finished or failed research", false),
    RUNS("runs", "Runs", "Team runs and automation failures", false),
    REMINDERS("reminders", "Reminders", "Reminders and daily digests", false),
}

object FeedNotificationChannels {
    const val CHANNEL_DESKTOP = "desktop"
    const val CHANNEL_MAIL = "mail"
    const val CHANNEL_MENTIONS = "mentions"
    const val CHANNEL_RESEARCH = "research"
    const val CHANNEL_RUNS = "runs"
    const val CHANNEL_REMINDERS = "reminders"

    /** Creates every channel idempotently; safe to call on every notification. */
    fun ensureCreated(context: Context) {
        val manager = NotificationManagerCompat.from(context)
        FeedChannel.entries.forEach { channel ->
            val importance =
                if (channel.highImportance) {
                    NotificationManager.IMPORTANCE_HIGH
                } else {
                    NotificationManager.IMPORTANCE_DEFAULT
                }
            val notificationChannel =
                NotificationChannel(channel.id, channel.displayName, importance).apply {
                    description = channel.description
                }
            manager.createNotificationChannel(notificationChannel)
        }
    }
}

/** One notification to post for one feed item. */
data class PlannedNotification(
    val itemId: String,
    val channel: FeedChannel,
    val title: String,
    val body: String,
    val uri: String,
)

/** Maps feed item kinds to channels, toggles and deep links. Pure, unit-tested. */
object FeedNotificationPlanner {
    const val MAX_BODY_CHARS = 200
    const val MAX_TITLE_CHARS = 120

    fun channelFor(kind: String): FeedChannel? =
        when (kind.trim().lowercase()) {
            "research_done", "research_failed" -> FeedChannel.RESEARCH
            "mail_alert" -> FeedChannel.MAIL
            "board_reply", "board_message" -> FeedChannel.MENTIONS
            "team_run_done", "automation_failed" -> FeedChannel.RUNS
            // Digest is a daily summary ("what is waiting today"), closest to reminders.
            "reminder", "digest" -> FeedChannel.REMINDERS
            else -> null
        }

    fun isEnabled(
        channel: FeedChannel,
        toggles: NotificationToggles,
    ): Boolean =
        when (channel) {
            FeedChannel.DESKTOP -> toggles.desktop
            FeedChannel.MAIL -> toggles.mail
            FeedChannel.MENTIONS -> toggles.mentions
            FeedChannel.RESEARCH -> toggles.research
            FeedChannel.RUNS -> toggles.runs
            FeedChannel.REMINDERS -> toggles.reminders
        }

    fun plan(
        items: List<FeedItem>,
        toggles: NotificationToggles,
    ): List<PlannedNotification> =
        items.distinctBy { it.id }.mapNotNull { item ->
            val channel = channelFor(item.kind) ?: return@mapNotNull null
            if (!isEnabled(channel, toggles)) return@mapNotNull null
            val title = trimText(item.title.ifBlank { "Biflok" }, MAX_TITLE_CHARS)
            val body = trimText(item.body.ifBlank { item.title }, MAX_BODY_CHARS)
            PlannedNotification(
                itemId = item.id,
                channel = channel,
                title = title,
                body = body,
                uri = FeedDeepLinks.uriFor(item),
            )
        }

    private fun trimText(
        raw: String,
        limit: Int,
    ): String {
        val clean = raw.replace(Regex("\\s+"), " ").trim()
        if (clean.length <= limit) return clean
        return clean.take(limit - 1).trimEnd() + "…"
    }
}

/** Resolves a feed item to a `biflok://` deep link, preferring the server link. */
object FeedDeepLinks {
    const val SCHEME_PREFIX = "biflok://"

    fun uriFor(item: FeedItem): String {
        val provided = item.link?.trim().orEmpty()
        val serverLink =
            provided.takeIf {
                it.startsWith(SCHEME_PREFIX) && it.length > SCHEME_PREFIX.length
            }
        val kind = item.kind.trim().lowercase()
        val ref = encodeSegment(item.id.substringAfterLast(':', "").trim())
        if (kind == "team_run_done") {
            // Server S-05 may still emit a Hive run link; team runs always open TeamRunRoute.
            val teamRef = ref.ifEmpty { refFromLink(serverLink) }
            return if (teamRef.isEmpty()) "biflok://team-run" else "biflok://team-run/$teamRef"
        }
        if (serverLink != null) return serverLink
        return when (kind) {
            "research_done", "research_failed" ->
                if (ref.isEmpty()) "biflok://research" else "biflok://research/$ref"
            "mail_alert" ->
                if (ref.isEmpty()) "biflok://mail-triage" else "biflok://mail-triage/items/$ref"
            "board_reply" ->
                if (ref.isEmpty()) "biflok://board" else "biflok://board/thread/$ref"
            // A message id is not a conversation id: without the server's link, open the inbox.
            "board_message" -> "biflok://board/messages"
            "automation_failed" ->
                if (ref.isEmpty()) "biflok://run" else "biflok://run/$ref"
            "reminder" -> "biflok://reminders"
            "digest" -> "biflok://today"
            else -> "biflok://today"
        }
    }

    private fun refFromLink(link: String?): String {
        val rest =
            link
                ?.takeIf { it.startsWith(SCHEME_PREFIX) }
                ?.substring(SCHEME_PREFIX.length)
                ?.substringBefore('#')
                ?.substringBefore('?')
                ?: return ""
        val segments = rest.split('/').filter { it.isNotBlank() }
        if (segments.size < 2) return ""
        return encodeSegment(segments.last())
    }

    private fun encodeSegment(segment: String): String {
        if (segment.isEmpty()) return ""
        val safe = segment.all { it.isLetterOrDigit() || it == '-' || it == '_' || it == '.' }
        if (safe) return segment
        return URLEncoder.encode(segment, "UTF-8").replace("+", "%20")
    }
}

/** Platform notification sink; kept as an interface so tests can observe planned posts. */
interface FeedNotifier {
    fun isPermitted(): Boolean

    fun notify(
        itemId: String,
        notification: PlannedNotification,
    ): Boolean
}

class AndroidFeedNotifier(
    context: Context,
    private val permissionCheck: (Context) -> Boolean = Companion::hasNotificationPermission,
) : FeedNotifier {
    private val appContext = context.applicationContext

    override fun isPermitted(): Boolean = permissionCheck(appContext)

    // Permission is checked at runtime through permissionCheck/isPermitted() (POST_NOTIFICATIONS on 33+).
    @SuppressLint("MissingPermission", "NotificationPermission")
    override fun notify(
        itemId: String,
        notification: PlannedNotification,
    ): Boolean {
        FeedNotificationChannels.ensureCreated(appContext)
        if (!isPermitted()) return false
        return try {
            val pendingIntent = deepLinkPendingIntent(appContext, itemId, notification.uri)
            val built =
                NotificationCompat
                    .Builder(appContext, notification.channel.id)
                    .setSmallIcon(R.drawable.ic_launcher_foreground)
                    .setContentTitle(notification.title)
                    .setContentText(notification.body)
                    .setStyle(NotificationCompat.BigTextStyle().bigText(notification.body))
                    .setAutoCancel(true)
                    .setCategory(NotificationCompat.CATEGORY_STATUS)
                    .setPriority(NotificationCompat.PRIORITY_DEFAULT)
                    .setContentIntent(pendingIntent)
                    .build()
            NotificationManagerCompat.from(appContext).notify(itemId, notificationId(itemId), built)
            true
        } catch (_: SecurityException) {
            false
        }
    }

    companion object {
        fun hasNotificationPermission(context: Context): Boolean {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
            return ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED
        }

        fun notificationId(itemId: String): Int = itemId.hashCode()

        fun deepLinkPendingIntent(
            context: Context,
            itemId: String,
            uri: String,
        ): PendingIntent {
            val intent =
                Intent(context, MainActivity::class.java).apply {
                    action = Intent.ACTION_VIEW
                    data = uri.toUri()
                    addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
                }
            return PendingIntent.getActivity(
                context,
                notificationId(itemId),
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        }
    }
}
