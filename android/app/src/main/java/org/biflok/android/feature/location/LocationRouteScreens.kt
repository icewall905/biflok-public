package org.biflok.android.feature.location

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.delay

/** Stateful entry for the Location sharing screen: asks for permissions and wires the view model. */
@Composable
fun LocationSettingsRouteScreen(
    viewModel: LocationSettingsViewModel,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val state by viewModel.uiState.collectAsState()
    // Re-read the grants whenever the screen comes back, e.g. from the system's permission page.
    var resumes by remember { mutableIntStateOf(0) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { resumes++ }
    val permissions =
        remember(resumes) {
            LocationPermissions(
                foreground = LocationSharing.hasForegroundPermission(context),
                background = LocationSharing.hasBackgroundPermission(context),
            )
        }
    val foregroundLauncher =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { result ->
            resumes++
            viewModel.onPermissionResult(result.values.any { it })
        }
    val backgroundLauncher =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { resumes++ }
    LocationSettingsScreen(
        state = state,
        permissions = permissions,
        actions =
            LocationSettingsActions(
                onSharingChange = { on ->
                    when {
                        !on -> viewModel.setSharing(false)
                        LocationSharing.hasForegroundPermission(context) -> viewModel.setSharing(true)
                        else ->
                            foregroundLauncher.launch(
                                arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION),
                            )
                    }
                },
                onIntervalChange = viewModel::setIntervalMinutes,
                onShareAssistantChange = viewModel::setShareAssistant,
                onShareHaChange = viewModel::setShareHa,
                onToggleViewer = viewModel::toggleViewer,
                onAllowAllTheTime = { backgroundLauncher.launch(Manifest.permission.ACCESS_BACKGROUND_LOCATION) },
                onOpenAppSettings = {
                    context.startActivity(
                        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", context.packageName, null))
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                    )
                },
                onRetry = viewModel::refresh,
            ),
        modifier = modifier,
    )
}

/** Stateful entry for Tracker: loads on open and every [refreshMillis] while the screen is in front. */
@Composable
fun FindMyRouteScreen(
    viewModel: FindMyViewModel,
    onOpenLocationSettings: () -> Unit,
    modifier: Modifier = Modifier,
    refreshMillis: Long = FIND_MY_REFRESH_MILLIS,
) {
    val state by viewModel.uiState.collectAsState()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (true) {
                viewModel.refresh()
                delay(refreshMillis)
            }
        }
    }
    FindMyScreen(
        state = state,
        onRefresh = viewModel::refresh,
        onSelect = viewModel::select,
        onOpenLocationSettings = onOpenLocationSettings,
        modifier = modifier,
    )
}

const val FIND_MY_REFRESH_MILLIS = 60_000L
