package org.biflok.android.feature.desktop

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.biflok.android.BiflokApp
import org.biflok.android.R
import org.biflok.android.feature.today.AndroidFeedNotifier
import org.biflok.android.feature.today.FeedNotificationChannels
import java.net.URLEncoder

/** Notification text for a running phone turn (pure; never includes frames or turn text). */
object RemoteTurnNotifications {
    fun stepText(state: RemoteState): String {
        val turn = state.turn ?: return "Finishing…"
        val lastStep =
            state.log
                .lastOrNull { it is RemoteLogEntry.Step && it.turnId == turn.id } as? RemoteLogEntry.Step
        return when {
            turn.state == "acting" && lastStep != null -> "Step ${turn.step.coerceAtLeast(
                lastStep.step,
            )} · ${stepLine(lastStep).substringBefore(" (step")}"
            else -> turnStatusText(turn)
        }
    }

    fun title(state: RemoteState): String = state.session?.let { "Desktop Bee on ${pcTitle(it)}" } ?: "Desktop Bee is working"

    fun deepLink(sessionId: String): String = "biflok://desktop/" + URLEncoder.encode(sessionId, Charsets.UTF_8.name())
}

/**
 * Foreground service that keeps a phone-originated turn's socket alive while the app is in the
 * background (05 §5.4): an ongoing notification with the current step and a Stop action, plus a
 * high-priority confirm notification with Allow / Decline. It ends when the phone turn ends.
 */
class RemoteTurnService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var link: RemoteLink? = null
    private var observeJob: Job? = null
    private var sessionId: String = ""
    private var postedConfirmId: String? = null
    private var started = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(
        intent: Intent?,
        flags: Int,
        startId: Int,
    ): Int {
        intent?.getStringExtra(EXTRA_SESSION)?.let { sessionId = it }
        if (!started) {
            startInForeground(buildOngoing(RemoteState()))
            started = true
        }
        val current = link ?: linkProvider(this)
        if (current == null) {
            finish()
            return START_NOT_STICKY
        }
        if (link == null) {
            link = current
            current.acquire()
            observe(current)
        }
        when (intent?.action) {
            ACTION_STOP ->
                current.state.value.turn
                    ?.id
                    ?.let(current::cancel)
            ACTION_CONFIRM -> {
                val actionId = intent.getStringExtra(EXTRA_ACTION_ID)
                if (actionId != null) {
                    current.confirm(actionId, intent.getBooleanExtra(EXTRA_OK, false))
                    cancelConfirmNotification()
                }
            }
        }
        return START_NOT_STICKY
    }

    private fun observe(current: RemoteLink) {
        observeJob =
            scope.launch {
                current.state.collect { state ->
                    if (state.phoneTurnRunning) {
                        notifyIfAllowed(ONGOING_ID, buildOngoing(state))
                        val confirm = state.confirm
                        if (confirm != null && confirm.id != postedConfirmId) {
                            postedConfirmId = confirm.id
                            notifyIfAllowed(CONFIRM_ID, buildConfirm(state, confirm))
                        } else if (confirm == null && postedConfirmId != null) {
                            cancelConfirmNotification()
                        }
                    } else {
                        finish()
                    }
                }
            }
    }

    private fun finish() {
        cancelConfirmNotification()
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        observeJob?.cancel()
        scope.cancel()
        cancelConfirmNotification()
        link?.release()
        link = null
        super.onDestroy()
    }

    private fun startInForeground(notification: Notification) {
        val type =
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING
            } else {
                0
            }
        ServiceCompat.startForeground(this, ONGOING_ID, notification, type)
    }

    private fun cancelConfirmNotification() {
        postedConfirmId = null
        NotificationManagerCompat.from(this).cancel(CONFIRM_ID)
    }

    @SuppressLint("MissingPermission")
    private fun notifyIfAllowed(
        id: Int,
        notification: Notification,
    ) {
        if (!AndroidFeedNotifier.hasNotificationPermission(this)) return
        NotificationManagerCompat.from(this).notify(id, notification)
    }

    private fun openScreenIntent(): PendingIntent =
        AndroidFeedNotifier.deepLinkPendingIntent(this, "desktop-remote-$sessionId", RemoteTurnNotifications.deepLink(sessionId))

    private fun serviceIntent(
        action: String,
        requestCode: Int,
        extras: Intent.() -> Unit = {},
    ): PendingIntent =
        PendingIntent.getService(
            this,
            requestCode,
            Intent(this, RemoteTurnService::class.java).setAction(action).apply(extras),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

    internal fun buildOngoing(state: RemoteState): Notification {
        ensureTurnChannel(this)
        return NotificationCompat
            .Builder(this, TURN_CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(RemoteTurnNotifications.title(state))
            .setContentText(RemoteTurnNotifications.stepText(state))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setCategory(NotificationCompat.CATEGORY_PROGRESS)
            .setContentIntent(openScreenIntent())
            .addAction(0, "Stop", serviceIntent(ACTION_STOP, REQUEST_STOP))
            .build()
    }

    internal fun buildConfirm(
        state: RemoteState,
        confirm: PendingConfirm,
    ): Notification {
        FeedNotificationChannels.ensureCreated(this)
        return NotificationCompat
            .Builder(this, FeedNotificationChannels.CHANNEL_DESKTOP)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(state.session?.let { "${pcTitle(it)} needs your OK" } ?: "Desktop Bee needs your OK")
            .setContentText(confirm.text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(confirm.text))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setAutoCancel(true)
            .setContentIntent(openScreenIntent())
            .addAction(
                0,
                "Decline",
                serviceIntent(ACTION_CONFIRM, REQUEST_DECLINE) {
                    putExtra(EXTRA_ACTION_ID, confirm.id)
                    putExtra(EXTRA_OK, false)
                },
            ).addAction(
                0,
                "Allow",
                serviceIntent(ACTION_CONFIRM, REQUEST_ALLOW) {
                    putExtra(EXTRA_ACTION_ID, confirm.id)
                    putExtra(EXTRA_OK, true)
                },
            ).build()
    }

    companion object {
        const val ACTION_START = "org.biflok.android.desktop.START_TURN"
        const val ACTION_STOP = "org.biflok.android.desktop.STOP_TURN"
        const val ACTION_CONFIRM = "org.biflok.android.desktop.CONFIRM"
        const val EXTRA_SESSION = "session"
        const val EXTRA_ACTION_ID = "action_id"
        const val EXTRA_OK = "ok"
        const val TURN_CHANNEL_ID = "desktop_turn"
        const val ONGOING_ID = 0x0D35_0001
        const val CONFIRM_ID = 0x0D35_0002
        private const val REQUEST_STOP = 1
        private const val REQUEST_DECLINE = 2
        private const val REQUEST_ALLOW = 3

        /** Where the service finds the app's shared socket; tests replace it. */
        @Volatile
        internal var linkProvider: (Context) -> RemoteLink? = { context ->
            (context.applicationContext as? BiflokApp)?.container?.activeRemoteLink
        }

        fun ensureTurnChannel(context: Context) {
            val channel =
                NotificationChannel(TURN_CHANNEL_ID, "Desktop Bee turn", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Shows the step a phone turn is on, with Stop"
                }
            NotificationManagerCompat.from(context).createNotificationChannel(channel)
        }

        /** Starts the service for a turn this phone just sent (called while the app is in front). */
        fun start(
            context: Context,
            sessionId: String,
        ) {
            val intent =
                Intent(context, RemoteTurnService::class.java)
                    .setAction(ACTION_START)
                    .putExtra(EXTRA_SESSION, sessionId)
            try {
                ContextCompat.startForegroundService(context, intent)
            } catch (_: IllegalStateException) {
                // Background start refused; the screen still shows the turn and STOP.
            } catch (_: SecurityException) {
                // Same: the foreground notification is a convenience, not a requirement.
            }
        }
    }
}
