package org.biflok.android.feature.location

import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.location.Location
import android.location.LocationManager
import android.os.BatteryManager
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import androidx.core.location.LocationListenerCompat
import androidx.core.location.LocationManagerCompat
import androidx.core.location.LocationRequestCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch
import org.biflok.android.BiflokApp
import org.biflok.android.R
import org.biflok.android.core.settings.LocationPreferences
import org.biflok.android.feature.today.AndroidFeedNotifier
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/** Permission checks and start / stop for [LocationService]. */
object LocationSharing {
    fun hasForegroundPermission(context: Context): Boolean =
        granted(context, Manifest.permission.ACCESS_FINE_LOCATION) ||
            granted(context, Manifest.permission.ACCESS_COARSE_LOCATION)

    fun hasFinePermission(context: Context): Boolean = granted(context, Manifest.permission.ACCESS_FINE_LOCATION)

    fun hasBackgroundPermission(context: Context): Boolean = granted(context, Manifest.permission.ACCESS_BACKGROUND_LOCATION)

    private fun granted(
        context: Context,
        permission: String,
    ): Boolean = ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    /** Starts reporting; a refused start (no permission, background limits) is left alone. */
    fun start(context: Context) {
        if (!hasForegroundPermission(context)) return
        try {
            ContextCompat.startForegroundService(context, Intent(context, LocationService::class.java))
        } catch (_: IllegalStateException) {
            // Background start refused; the app starts it again when it is next opened.
        } catch (_: SecurityException) {
            // Same.
        }
    }

    fun stop(context: Context) {
        context.stopService(Intent(context, LocationService::class.java))
    }
}

/** What the settings screen uses to start and stop reporting; tests replace it. */
interface LocationServiceControl {
    fun start()

    fun stop()
}

class AndroidLocationServiceControl(
    context: Context,
) : LocationServiceControl {
    private val appContext = context.applicationContext

    override fun start() = LocationSharing.start(appContext)

    override fun stop() = LocationSharing.stop(appContext)
}

/**
 * Reports this phone's location while sharing is on: an ongoing low-importance notification with
 * Stop, one upload as soon as it starts and then at most one per chosen interval. A 409 from the
 * server (sharing turned off elsewhere) turns the switch off here and ends the service.
 */
class LocationService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var started = false
    private var watchJob: Job? = null
    private var stopping = false
    private val listener = LocationListenerCompat { location -> onLocation(location) }
    private lateinit var uploader: LocationUploader
    private lateinit var repository: LocationDataSource
    private lateinit var preferences: LocationPreferences

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(
        intent: Intent?,
        flags: Int,
        startId: Int,
    ): Int {
        if (!started) {
            // Without the permission startForeground throws on Android 14+; and a service that
            // never went foreground must not linger, so it ends here without being restarted.
            if (!LocationSharing.hasForegroundPermission(this)) {
                stopSelf()
                return START_NOT_STICKY
            }
            val notification = buildNotification(null)
            val type = ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
            try {
                ServiceCompat.startForeground(this, NOTIFICATION_ID, notification, type)
            } catch (_: RuntimeException) {
                // Not allowed to report from here (permission gone, background start); the app retries.
                stopSelf()
                return START_NOT_STICKY
            }
            started = true
        }
        if (intent?.action == ACTION_STOP) {
            stopSharing()
            return START_NOT_STICKY
        }
        if (!LocationSharing.hasForegroundPermission(this)) {
            finish()
            return START_NOT_STICKY
        }
        if (watchJob == null) begin()
        return START_STICKY
    }

    private fun begin() {
        val container = (application as BiflokApp).container
        preferences = container.appSettings
        repository = LocationRepository.fromContainer(container)
        uploader =
            LocationUploader(
                repository = repository,
                throttle = UploadThrottle(UploadThrottle.minutes(LocationIntervals.DEFAULT_MINUTES)),
                battery = ::batteryPercent,
            )
        watchJob =
            scope.launch {
                if (!preferences.sharingAllowedForCurrentAccount()) {
                    finish()
                    return@launch
                }
                preferences.locationIntervalMinutes.distinctUntilChanged().collectLatest { raw ->
                    val minutes = LocationIntervals.normalize(raw)
                    uploader.setIntervalMinutes(minutes)
                    listen(minutes)
                }
            }
    }

    @SuppressLint("MissingPermission")
    private fun listen(minutes: Int) {
        val manager = getSystemService(LocationManager::class.java) ?: return
        stopListening()
        val intervalMillis = UploadThrottle.minutes(minutes)
        val request =
            LocationRequestCompat
                .Builder(intervalMillis)
                .setQuality(LocationRequestCompat.QUALITY_BALANCED_POWER_ACCURACY)
                .setMinUpdateIntervalMillis(intervalMillis / 2)
                .build()
        val executor = ContextCompat.getMainExecutor(this)
        val providers = providers(manager)
        try {
            providers.forEach { provider ->
                LocationManagerCompat.requestLocationUpdates(manager, provider, request, executor, listener)
            }
            // One fix now, so the server hears from the phone as soon as sharing starts.
            providers.firstOrNull()?.let { provider ->
                LocationManagerCompat.getCurrentLocation(
                    manager,
                    provider,
                    null as android.os.CancellationSignal?,
                    executor,
                ) { location: Location? -> location?.let(::onLocation) }
            }
        } catch (_: SecurityException) {
            finish()
        } catch (_: IllegalArgumentException) {
            // A provider went away between the check and the request; the others still report.
        }
    }

    private fun providers(manager: LocationManager): List<String> {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            LocationManagerCompat.hasProvider(manager, LocationManager.FUSED_PROVIDER)
        ) {
            return listOf(LocationManager.FUSED_PROVIDER)
        }
        return buildList {
            if (LocationSharing.hasFinePermission(this@LocationService) &&
                LocationManagerCompat.hasProvider(manager, LocationManager.GPS_PROVIDER)
            ) {
                add(LocationManager.GPS_PROVIDER)
            }
            if (LocationManagerCompat.hasProvider(manager, LocationManager.NETWORK_PROVIDER)) {
                add(LocationManager.NETWORK_PROVIDER)
            }
        }
    }

    private fun onLocation(location: Location) {
        if (stopping) return
        val fix =
            LocationFix(
                lat = location.latitude,
                lon = location.longitude,
                timeMillis = location.time,
                accuracyM = if (location.hasAccuracy()) location.accuracy.toDouble() else null,
                altitudeM = if (location.hasAltitude()) location.altitude else null,
                speedMps = if (location.hasSpeed()) location.speed.toDouble() else null,
            )
        scope.launch {
            // Checked on every fix: another account may have signed in since the service started.
            if (!preferences.sharingAllowedForCurrentAccount()) {
                finish()
                return@launch
            }
            when (uploader.onFix(fix)) {
                is UploadResult.Sent -> notifyIfAllowed(buildNotification(System.currentTimeMillis()))
                UploadResult.SharingOff -> {
                    preferences.setLocationSharing(false)
                    finish()
                }
                UploadResult.SignedOut -> finish()
                is UploadResult.Failed, UploadResult.Skipped -> Unit
            }
        }
    }

    /** The notification's Stop: off here and on the server, which deletes the stored point. */
    private fun stopSharing() {
        stopping = true
        scope.launch {
            val container = (application as BiflokApp).container
            container.appSettings.setLocationSharing(false)
            LocationRepository.fromContainer(container).turnSharingOff()
            finish()
        }
    }

    private fun batteryPercent(): Int? {
        val manager = getSystemService(BatteryManager::class.java) ?: return null
        val value = manager.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
        return value.takeIf { it in 0..100 }
    }

    private fun finish() {
        stopping = true
        stopListening()
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    /** Removing a listener needs no permission; lint cannot tell, so the call is kept in one place. */
    @SuppressLint("MissingPermission")
    private fun stopListening() {
        val manager = getSystemService(LocationManager::class.java) ?: return
        try {
            LocationManagerCompat.removeUpdates(manager, listener)
        } catch (_: SecurityException) {
            // Nothing was registered without the permission.
        }
    }

    override fun onDestroy() {
        stopListening()
        scope.cancel()
        super.onDestroy()
    }

    @SuppressLint("MissingPermission")
    private fun notifyIfAllowed(notification: Notification) {
        if (!AndroidFeedNotifier.hasNotificationPermission(this)) return
        NotificationManagerCompat.from(this).notify(NOTIFICATION_ID, notification)
    }

    private fun buildNotification(lastSentMillis: Long?): Notification {
        ensureChannel(this)
        val text =
            lastSentMillis?.let { "Last sent at " + TIME.format(Instant.ofEpochMilli(it)) }
                ?: "Your people and assistants see what you chose in Settings."
        return NotificationCompat
            .Builder(this, CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle("Sharing your location with Biflok")
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setContentIntent(AndroidFeedNotifier.deepLinkPendingIntent(this, "location-sharing", DEEP_LINK))
            .addAction(
                0,
                "Stop",
                PendingIntent.getService(
                    this,
                    REQUEST_STOP,
                    Intent(this, LocationService::class.java).setAction(ACTION_STOP),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                ),
            ).build()
    }

    companion object {
        const val ACTION_STOP = "org.biflok.android.location.STOP"
        const val CHANNEL_ID = "location_sharing"
        const val NOTIFICATION_ID = 0x10C4_0001
        const val DEEP_LINK = "biflok://location"
        private const val REQUEST_STOP = 1
        private val TIME = DateTimeFormatter.ofPattern("HH:mm").withZone(ZoneId.systemDefault())

        fun ensureChannel(context: Context) {
            val channel =
                NotificationChannel(CHANNEL_ID, "Location sharing", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Shown while the phone shares its location, with Stop"
                }
            NotificationManagerCompat.from(context).createNotificationChannel(channel)
        }
    }
}
