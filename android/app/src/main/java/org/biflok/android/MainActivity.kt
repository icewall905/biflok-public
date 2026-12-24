package org.biflok.android

import android.Manifest
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.fragment.app.FragmentActivity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import org.biflok.android.core.nav.BiflokNavHost
import org.biflok.android.core.nav.BottomTab
import org.biflok.android.core.nav.SignInRoute
import org.biflok.android.core.nav.TodayRoute
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ContextIntentLauncher
import org.biflok.android.core.net.ReachabilityState
import org.biflok.android.core.net.WireGuardHelper
import org.biflok.android.core.ui.AppLockAuthenticator
import org.biflok.android.core.ui.AppLockGate
import org.biflok.android.core.ui.BiometricAppLockAuthenticator
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.feature.auth.AuthViewModel
import org.biflok.android.feature.auth.SessionState
import org.biflok.android.feature.chat.ChatCacheCleanup
import org.biflok.android.feature.location.AndroidLocationServiceControl
import org.biflok.android.feature.location.LocationSharing
import org.biflok.android.feature.location.LocationSignOut
import org.biflok.android.feature.location.resumeLocationSharing
import org.biflok.android.feature.today.AndroidFeedNotifier
import org.biflok.android.feature.today.FeedWorker
import org.biflok.android.feature.widget.WidgetRefresh

class MainActivity : FragmentActivity() {
    private val pendingDeepLink = MutableStateFlow<String?>(null)
    private val notificationPermissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { _ -> }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        if (savedInstanceState == null) {
            takeDeepLink(intent)?.let { pendingDeepLink.value = it }
        } else {
            pendingDeepLink.value = restorePendingDeepLink(savedInstanceState)
        }
        val container = (application as BiflokApp).container
        val settings = container.appSettings
        ChatCacheCleanup.register(container, applicationContext)
        val reachability = container.reachability
        val wireGuardHelper =
            WireGuardHelper(
                launcher = ContextIntentLauncher(this),
                appPackageName = packageName,
            )
        val authenticator = BiometricAppLockAuthenticator(this)
        val locationSignOut =
            LocationSignOut(settings, AndroidLocationServiceControl(this), container.applicationScope)
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                reachability.poll()
            }
        }
        lifecycleScope.launch {
            // Sharing resumes once a session is signed in (app open, or signing back in), and only
            // for the account it was turned on for; a switch left on for another account is cleared.
            container.sessionRepository.state
                .map { it is SessionState.SignedIn }
                .distinctUntilChanged()
                .collect { signedIn ->
                    if (signedIn) WidgetRefresh.request(applicationContext)
                    if (signedIn && LocationSharing.hasForegroundPermission(this@MainActivity)) {
                        resumeLocationSharing(settings, AndroidLocationServiceControl(this@MainActivity))
                    }
                }
        }
        lifecycleScope.launch {
            settings.pollIntervalMinutes.distinctUntilChanged().collectLatest { minutes ->
                FeedWorker.schedule(applicationContext, minutes)
            }
        }
        lifecycleScope.launch {
            settings.widgetDetails.distinctUntilChanged().drop(1).collect {
                WidgetRefresh.redraw(applicationContext)
            }
        }
        val requestNotificationPermission: () -> Unit = {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                !AndroidFeedNotifier.hasNotificationPermission(this@MainActivity)
            ) {
                container.applicationScope.launch {
                    settings.setNotificationPermissionAsked(true)
                }
                try {
                    notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                } catch (_: RuntimeException) {
                    // Permission request is optional; notifications simply stay off if it fails.
                }
            }
        }
        setContent {
            val bottomTabs by settings.bottomTabs.collectAsState(initial = null)
            val serverUrl by settings.serverUrl.collectAsState(initial = ApiClient.DEFAULT_SERVER_URL)
            val reachabilityState by reachability.state.collectAsState()
            val deepLink by pendingDeepLink.collectAsState()
            val notificationPermissionAsked by
                settings.notificationPermissionAsked.collectAsState(initial = true)
            val authViewModel: AuthViewModel =
                viewModel(factory = AuthViewModel.factory(container = container))
            AppLockSettingGate(settings.appLockEnabled) { appLockEnabled ->
                BiflokAppContent(
                    appLockEnabled = appLockEnabled,
                    serverUrl = serverUrl,
                    authenticator = authenticator,
                    bottomTabs = BottomTab.fromNames(bottomTabs),
                    authViewModel = authViewModel,
                    reachabilityState = reachabilityState,
                    onOpenWireGuard = { wireGuardHelper.open() },
                    onRetryReachability = { reachability.retry(this@MainActivity.lifecycleScope) },
                    deepLink = deepLink,
                    onDeepLinkConsumed = { pendingDeepLink.value = null },
                    notificationPermissionAsked = notificationPermissionAsked,
                    onRequestNotificationPermission = requestNotificationPermission,
                    onDisableAppLock = { lifecycleScope.launch { settings.setAppLockEnabled(false) } },
                    onSignOut = {
                        locationSignOut.run()
                        authViewModel.signOut()
                    },
                )
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        takeDeepLink(intent)?.let { pendingDeepLink.value = it }
    }

    /** What was read, answered or added in the app shows on the home screen without a wait. */
    override fun onStop() {
        super.onStop()
        if (!isChangingConfigurations) WidgetRefresh.request(applicationContext)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        savePendingDeepLink(outState, pendingDeepLink.value)
    }

    companion object {
        internal const val PENDING_DEEP_LINK_KEY = "org.biflok.android.pending_deep_link"
    }
}

/** Extracts a `biflok://` VIEW intent data URI, if present. */
internal fun deepLinkFromIntent(intent: Intent?): String? {
    if (intent == null || intent.action != Intent.ACTION_VIEW) return null
    return intent.dataString?.trim()?.takeIf { it.startsWith("biflok://", ignoreCase = true) }
}

/** Extracts the pending deep link and clears the intent data so NavController cannot auto-handle it. */
internal fun takeDeepLink(intent: Intent?): String? {
    val deepLink = deepLinkFromIntent(intent) ?: return null
    intent?.data = null
    return deepLink
}

internal fun savePendingDeepLink(
    outState: Bundle,
    deepLink: String?,
) {
    if (deepLink == null) {
        outState.remove(MainActivity.PENDING_DEEP_LINK_KEY)
    } else {
        outState.putString(MainActivity.PENDING_DEEP_LINK_KEY, deepLink)
    }
}

internal fun restorePendingDeepLink(savedInstanceState: Bundle?): String? =
    savedInstanceState?.getString(MainActivity.PENDING_DEEP_LINK_KEY)

/** Waits for the saved app-lock setting before rendering, so the default cannot prompt first. */
@Composable
internal fun AppLockSettingGate(
    appLockEnabled: Flow<Boolean>,
    content: @Composable (Boolean) -> Unit,
) {
    val enabled = appLockEnabled.collectAsState(initial = null).value
    if (enabled != null) {
        content(enabled)
    }
}

@Composable
internal fun BiflokAppContent(
    appLockEnabled: Boolean,
    serverUrl: String,
    authenticator: AppLockAuthenticator,
    authViewModel: AuthViewModel,
    reachabilityState: ReachabilityState = ReachabilityState.Online,
    bottomTabs: List<BottomTab> = BottomTab.DEFAULT,
    onOpenWireGuard: () -> Unit = {},
    onRetryReachability: () -> Unit = {},
    deepLink: String? = null,
    onDeepLinkConsumed: () -> Unit = {},
    notificationPermissionAsked: Boolean = true,
    onRequestNotificationPermission: (() -> Unit)? = null,
    onDisableAppLock: (() -> Unit)? = null,
    onSignOut: () -> Unit = { authViewModel.signOut() },
) {
    LaunchedEffect(authViewModel) {
        authViewModel.restoreSession()
    }
    BiflokTheme {
        AppLockGate(
            appLockEnabled = appLockEnabled,
            authenticator = authenticator,
            onDisableAppLock = onDisableAppLock,
        ) {
            val authState by authViewModel.uiState.collectAsState()
            val restoring by authViewModel.restoring.collectAsState()
            val signedIn = authState.signedIn != null
            LaunchedEffect(signedIn, notificationPermissionAsked) {
                if (signedIn && !notificationPermissionAsked) {
                    onRequestNotificationPermission?.invoke()
                }
            }
            if (restoring) {
                Box(
                    modifier = Modifier.fillMaxSize().testTag("auth_restoring"),
                    contentAlignment = Alignment.Center,
                ) {
                    CircularProgressIndicator()
                }
            } else {
                val startDestination =
                    remember {
                        if (authState.signedIn != null) {
                            TodayRoute
                        } else {
                            SignInRoute
                        }
                    }
                BiflokNavHost(
                    serverUrl = serverUrl,
                    accountName = authState.signedIn?.username,
                    accountRole = authState.signedIn?.role,
                    onSignOut = onSignOut,
                    startDestination = startDestination,
                    bottomTabs = bottomTabs,
                    reachabilityState = reachabilityState,
                    onOpenWireGuard = onOpenWireGuard,
                    onRetryReachability = onRetryReachability,
                    authViewModel = authViewModel,
                    deepLink = deepLink,
                    onDeepLinkConsumed = onDeepLinkConsumed,
                )
            }
        }
    }
}
