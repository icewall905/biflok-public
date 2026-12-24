package org.biflok.android.core.net

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.provider.Settings
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.IOException
import java.util.concurrent.TimeUnit

enum class ReachabilityState {
    Online,
    Offline,
    Unreachable,
}

/** Reports whether the device currently has an Android-validated internet network. */
fun interface NetworkStatus {
    fun hasValidatedNetwork(): Boolean
}

@SuppressLint("MissingPermission")
class ConnectivityManagerNetworkStatus(
    context: Context,
) : NetworkStatus {
    private val appContext = context.applicationContext

    override fun hasValidatedNetwork(): Boolean =
        runCatching {
            val manager = appContext.getSystemService(ConnectivityManager::class.java) ?: return false
            val network = manager.activeNetwork ?: return false
            val capabilities = manager.getNetworkCapabilities(network) ?: return false
            capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
                capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
        }.getOrDefault(false)
}

/** Probes the Biflok server's `/healthz` endpoint. */
fun interface HealthProbe {
    suspend fun isHealthy(serverUrl: String): Boolean
}

class OkHttpHealthProbe(
    private val client: OkHttpClient = defaultHealthClient(),
) : HealthProbe {
    override suspend fun isHealthy(serverUrl: String): Boolean {
        val url = healthzUrl(serverUrl) ?: return false
        return withContext(Dispatchers.IO) {
            try {
                val request =
                    Request
                        .Builder()
                        .url(url)
                        .get()
                        .build()
                client.newCall(request).execute().use { response -> response.isSuccessful }
            } catch (error: CancellationException) {
                throw error
            } catch (_: IOException) {
                false
            } catch (_: Exception) {
                false
            }
        }
    }

    companion object {
        const val HEALTH_PATH = "/healthz"
        const val DEFAULT_TIMEOUT_SECONDS = 3L

        fun healthzUrl(serverUrl: String): HttpUrl? {
            val trimmed = serverUrl.trim().trimEnd('/')
            if (trimmed.isEmpty()) return null
            val base = trimmed.removeSuffix("/admin/api").trimEnd('/')
            if (base.isEmpty()) return null
            return "$base$HEALTH_PATH".toHttpUrlOrNull()
        }

        private fun defaultHealthClient(): OkHttpClient =
            OkHttpClient
                .Builder()
                .connectTimeout(DEFAULT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .readTimeout(DEFAULT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .writeTimeout(DEFAULT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .callTimeout(DEFAULT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .retryOnConnectionFailure(false)
                .build()
    }
}

/**
 * Combines Android's validated network status with a `/healthz` probe:
 * - no validated network → [ReachabilityState.Offline]
 * - network present but `/healthz` fails/times out → [ReachabilityState.Unreachable]
 * - `/healthz` succeeds → [ReachabilityState.Online]
 */
class Reachability(
    private val networkStatus: NetworkStatus,
    private val healthProbe: HealthProbe,
    private val serverUrlProvider: suspend () -> String = { ApiClient.DEFAULT_SERVER_URL },
    private val probeIntervalMillis: Long = DEFAULT_PROBE_INTERVAL_MILLIS,
) {
    private val _state = MutableStateFlow(ReachabilityState.Offline)
    val state: StateFlow<ReachabilityState> = _state.asStateFlow()

    private val mutex = Mutex()

    /** Runs one probe and publishes the resulting state. */
    suspend fun refresh(): ReachabilityState =
        mutex.withLock {
            val next =
                when {
                    !networkStatus.hasValidatedNetwork() -> ReachabilityState.Offline
                    probeHealth() -> ReachabilityState.Online
                    else -> ReachabilityState.Unreachable
                }
            _state.value = next
            next
        }

    private suspend fun probeHealth(): Boolean =
        try {
            healthProbe.isHealthy(serverUrlProvider())
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            false
        }

    /** Triggers a probe in [scope] (used by the banner's Retry button). */
    fun retry(scope: CoroutineScope): Job = scope.launch { refresh() }

    /** Probes immediately and then periodically until the caller cancels. */
    suspend fun poll() {
        while (currentCoroutineContext().isActive) {
            refresh()
            delay(probeIntervalMillis)
        }
    }

    companion object {
        const val DEFAULT_PROBE_INTERVAL_MILLIS = 30_000L
    }
}

const val WIREGUARD_PACKAGE_NAME = "com.wireguard.android"

fun wireGuardLaunchIntent(): Intent =
    Intent(Intent.ACTION_MAIN).apply {
        addCategory(Intent.CATEGORY_LAUNCHER)
        setPackage(WIREGUARD_PACKAGE_NAME)
    }

fun appDetailsIntent(packageName: String): Intent =
    Intent(
        Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
        Uri.fromParts("package", packageName, null),
    )

fun appSettingsIntent(): Intent = Intent(Settings.ACTION_SETTINGS)

/** Injectable intent launch seam so [WireGuardHelper] is unit-testable. */
interface IntentLauncher {
    fun launch(intent: Intent): Boolean
}

class ContextIntentLauncher(
    context: Context,
) : IntentLauncher {
    private val appContext = context.applicationContext

    override fun launch(intent: Intent): Boolean =
        runCatching {
            val activityIntent = Intent(intent).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            appContext.startActivity(activityIntent)
            true
        }.getOrDefault(false)
}

/**
 * Opens the WireGuard app for package [WIREGUARD_PACKAGE_NAME], falling back to this app's
 * settings and then system settings. Never throws.
 */
class WireGuardHelper(
    private val launcher: IntentLauncher,
    private val appPackageName: String,
) {
    fun open(): Boolean {
        val candidates =
            listOf(
                wireGuardLaunchIntent(),
                appDetailsIntent(appPackageName),
                appSettingsIntent(),
            )
        return candidates.any { intent ->
            runCatching { launcher.launch(intent) }.getOrDefault(false)
        }
    }
}
