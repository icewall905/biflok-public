package org.biflok.android.core.ui

import android.os.Build
import android.os.SystemClock
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Fingerprint
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner
import androidx.lifecycle.viewmodel.compose.viewModel
import org.biflok.android.core.ui.theme.BiflokTheme

const val APP_LOCK_BACKGROUND_TIMEOUT_MS = 5 * 60 * 1000L

enum class AppLockResult {
    Success,
    Error,
    Canceled,
    Unavailable,
}

fun interface AppLockAuthenticator {
    fun authenticate(onResult: (AppLockResult) -> Unit)
}

internal fun biometricAllowedAuthenticators(sdkInt: Int): Int =
    if (sdkInt >= Build.VERSION_CODES.R) {
        BiometricManager.Authenticators.BIOMETRIC_WEAK or
            BiometricManager.Authenticators.DEVICE_CREDENTIAL
    } else {
        BiometricManager.Authenticators.BIOMETRIC_WEAK
    }

internal fun buildBiometricPromptInfo(
    title: String,
    subtitle: String,
    sdkInt: Int = Build.VERSION.SDK_INT,
): BiometricPrompt.PromptInfo {
    val builder =
        BiometricPrompt.PromptInfo
            .Builder()
            .setTitle(title)
            .setSubtitle(subtitle)
            .setAllowedAuthenticators(biometricAllowedAuthenticators(sdkInt))
    if (sdkInt < Build.VERSION_CODES.R) {
        // Pre-R PromptInfo requires either DEVICE_CREDENTIAL or a negative button.
        builder.setNegativeButtonText("Cancel")
    }
    return builder.build()
}

/** Biometric or device-credential prompt backed by androidx.biometric. */
class BiometricAppLockAuthenticator(
    private val activity: FragmentActivity,
    private val title: String = "Unlock Biflok",
    private val subtitle: String = "Confirm it's you to continue",
) : AppLockAuthenticator {
    override fun authenticate(onResult: (AppLockResult) -> Unit) {
        val allowedAuthenticators = biometricAllowedAuthenticators(Build.VERSION.SDK_INT)
        val manager = BiometricManager.from(activity)
        if (manager.canAuthenticate(allowedAuthenticators) != BiometricManager.BIOMETRIC_SUCCESS) {
            onResult(AppLockResult.Unavailable)
            return
        }

        val executor = ContextCompat.getMainExecutor(activity)
        val prompt =
            BiometricPrompt(
                activity,
                executor,
                object : BiometricPrompt.AuthenticationCallback() {
                    override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                        onResult(AppLockResult.Success)
                    }

                    override fun onAuthenticationError(
                        errorCode: Int,
                        errString: CharSequence,
                    ) {
                        val result =
                            when (errorCode) {
                                BiometricPrompt.ERROR_USER_CANCELED,
                                BiometricPrompt.ERROR_NEGATIVE_BUTTON,
                                BiometricPrompt.ERROR_CANCELED,
                                -> AppLockResult.Canceled
                                else -> AppLockResult.Error
                            }
                        onResult(result)
                    }

                    override fun onAuthenticationFailed() {
                        // Keep the system prompt open; the user can try again or cancel.
                    }
                },
            )
        runCatching {
            val promptInfo = buildBiometricPromptInfo(title, subtitle)
            prompt.authenticate(promptInfo)
        }.onFailure { onResult(AppLockResult.Error) }
    }
}

/** Tracks cold-start lock and relocking after the app spends at least five minutes in background. */
class AppLockTracker(
    private val timeoutMillis: Long = APP_LOCK_BACKGROUND_TIMEOUT_MS,
    private val nowMillis: () -> Long = { SystemClock.elapsedRealtime() },
    initiallyLocked: Boolean = true,
) {
    var locked: Boolean = initiallyLocked
        private set

    private var backgroundedAtMillis: Long? = null

    fun onStart() {
        val backgroundedAt = backgroundedAtMillis ?: return
        backgroundedAtMillis = null
        if (!locked && nowMillis() - backgroundedAt >= timeoutMillis) {
            locked = true
        }
    }

    fun onStop() {
        backgroundedAtMillis = if (locked) null else nowMillis()
    }

    fun unlock() {
        locked = false
        backgroundedAtMillis = null
    }

    fun lock() {
        locked = true
        backgroundedAtMillis = null
    }
}

/** Activity-scoped owner so unlock survives configuration changes but resets on cold start. */
class AppLockViewModel : ViewModel() {
    private var tracker: AppLockTracker? = null

    fun tracker(
        timeoutMillis: Long,
        nowMillis: () -> Long,
    ): AppLockTracker = tracker ?: AppLockTracker(timeoutMillis, nowMillis).also { tracker = it }
}

@Composable
fun AppLockGate(
    appLockEnabled: Boolean,
    authenticator: AppLockAuthenticator?,
    modifier: Modifier = Modifier,
    timeoutMillis: Long = APP_LOCK_BACKGROUND_TIMEOUT_MS,
    nowMillis: () -> Long = { SystemClock.elapsedRealtime() },
    onDisableAppLock: (() -> Unit)? = null,
    content: @Composable () -> Unit,
) {
    val viewModelStoreOwner = LocalViewModelStoreOwner.current
    val tracker =
        if (viewModelStoreOwner != null) {
            val viewModel: AppLockViewModel = viewModel(viewModelStoreOwner = viewModelStoreOwner)
            remember(viewModel, timeoutMillis) { viewModel.tracker(timeoutMillis, nowMillis) }
        } else {
            remember(timeoutMillis, nowMillis) { AppLockTracker(timeoutMillis, nowMillis) }
        }
    var locked by remember(tracker) { mutableStateOf(tracker.locked) }
    var status by remember { mutableStateOf<AppLockResult?>(null) }
    var authenticating by remember { mutableStateOf(false) }
    val lifecycleOwner = LocalLifecycleOwner.current
    val context = LocalContext.current
    val fallbackAuthenticator =
        remember(context) {
            (context as? FragmentActivity)?.let { BiometricAppLockAuthenticator(it) }
        }
    val effectiveAuthenticator = authenticator ?: fallbackAuthenticator

    DisposableEffect(lifecycleOwner, appLockEnabled, tracker) {
        if (!appLockEnabled) {
            onDispose {}
        } else {
            val observer =
                LifecycleEventObserver { _, event ->
                    when (event) {
                        Lifecycle.Event.ON_START -> {
                            val wasLocked = tracker.locked
                            tracker.onStart()
                            if (!wasLocked && tracker.locked) {
                                status = null
                            }
                            locked = tracker.locked
                        }
                        Lifecycle.Event.ON_STOP -> tracker.onStop()
                        else -> Unit
                    }
                }
            lifecycleOwner.lifecycle.addObserver(observer)
            onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
        }
    }

    val startAuthentication: () -> Unit = {
        if (!authenticating) {
            val currentAuthenticator = effectiveAuthenticator
            if (currentAuthenticator == null) {
                status = AppLockResult.Unavailable
            } else {
                authenticating = true
                status = null
                currentAuthenticator.authenticate { result ->
                    authenticating = false
                    status = result
                    if (result == AppLockResult.Success) {
                        tracker.unlock()
                        locked = false
                    }
                }
            }
        }
    }

    LaunchedEffect(appLockEnabled, locked, effectiveAuthenticator, tracker) {
        if (appLockEnabled && locked && status == null) {
            startAuthentication()
        }
    }

    if (!appLockEnabled || !locked) {
        content()
        return
    }

    LockedScreen(
        status = status,
        authenticating = authenticating,
        onUnlock = {
            status = null
            startAuthentication()
        },
        // With no screen lock on the phone there is nothing to unlock with, so app lock would
        // shut the person out for good; let them turn it off instead (Settings turns it back on).
        onDisableAppLock = onDisableAppLock.takeIf { status == AppLockResult.Unavailable },
        modifier = modifier,
    )
}

@Composable
private fun LockedScreen(
    status: AppLockResult?,
    authenticating: Boolean,
    onUnlock: () -> Unit,
    modifier: Modifier = Modifier,
    onDisableAppLock: (() -> Unit)? = null,
) {
    val message =
        when (status) {
            AppLockResult.Unavailable ->
                "Set up a screen lock or biometrics on this device to use app lock."
            AppLockResult.Canceled -> "Authentication cancelled. Unlock to continue."
            AppLockResult.Error -> "Authentication failed. Try again."
            AppLockResult.Success, null ->
                if (authenticating) "Waiting for authentication…" else "Unlock to continue."
        }
    Surface(
        modifier = modifier.fillMaxSize(),
        color = MaterialTheme.colorScheme.background,
    ) {
        Column(
            modifier =
                Modifier
                    .fillMaxSize()
                    .honeycombBackground(MaterialTheme.colorScheme.primary.copy(alpha = 0.05f))
                    .padding(24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            BiflokMark(size = 72.dp, animated = authenticating)
            Text(
                text = "Biflok is locked",
                style = MaterialTheme.typography.headlineSmall,
                modifier = Modifier.padding(top = 16.dp),
            )
            Text(
                text = message,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
                modifier = Modifier.padding(top = 8.dp),
            )
            Button(
                onClick = onUnlock,
                enabled = !authenticating,
                modifier = Modifier.padding(top = 24.dp).heightIn(min = 48.dp),
            ) {
                Icon(Icons.Outlined.Fingerprint, contentDescription = null, modifier = Modifier.size(20.dp))
                Text("Unlock", modifier = Modifier.padding(start = 8.dp))
            }
            if (onDisableAppLock != null) {
                TextButton(
                    onClick = onDisableAppLock,
                    modifier = Modifier.padding(top = 8.dp).heightIn(min = 48.dp).testTag("app_lock_disable"),
                ) {
                    Text("Continue without app lock")
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun AppLockGatePreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        AppLockGate(
            appLockEnabled = true,
            authenticator = AppLockAuthenticator { callback -> callback(AppLockResult.Canceled) },
            content = { Text("Unlocked content") },
        )
    }
}
