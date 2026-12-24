package org.biflok.android.feature.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mikepenz.aboutlibraries.Libs
import com.mikepenz.aboutlibraries.ui.compose.m3.LibrariesContainer
import com.mikepenz.aboutlibraries.util.withContext
import org.biflok.android.BuildConfig
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.theme.BiflokTheme

@Composable
fun rememberLicences(): Libs {
    val context = LocalContext.current
    return remember(context) {
        runCatching {
            Libs.Builder().withContext(context.applicationContext).build()
        }.getOrElse {
            Libs(emptyList(), emptySet())
        }
    }
}

@Composable
fun AboutScreen(
    state: AboutUiState,
    onRetry: () -> Unit,
    modifier: Modifier = Modifier,
    appVersionName: String = BuildConfig.VERSION_NAME,
    appVersionCode: Int = BuildConfig.VERSION_CODE,
    libs: Libs? = null,
) {
    val licences = libs ?: rememberLicences()
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp)
                .testTag("about_screen"),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Text(
            text = "About",
            style = MaterialTheme.typography.headlineMedium,
        )
        Card(modifier = Modifier.fillMaxWidth().testTag("about_app_card")) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    text = "Biflok for Android",
                    style = MaterialTheme.typography.titleMedium,
                )
                Text(
                    text = "Version $appVersionName (build $appVersionCode)",
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.testTag("about_version"),
                )
            }
        }
        Card(modifier = Modifier.fillMaxWidth().testTag("about_session_card")) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = "Account and server",
                    style = MaterialTheme.typography.titleMedium,
                )
                if (state.loading && state.session == null && !state.isAdmin) {
                    Text(
                        text = "Reading your session…",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("about_loading"),
                    )
                }
                if (state.sessionError != null) {
                    InlineRetry(
                        message = state.sessionError,
                        onRetry = onRetry,
                        tag = "about_session_error",
                    )
                } else if (state.session != null) {
                    val role =
                        if (state.session.role.isBlank()) "unknown" else state.session.role.trim()
                    Text(
                        text = "Signed in as ${state.session.username.ifBlank { "unknown" }} ($role)",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.testTag("about_session"),
                    )
                }
                if (state.isAdmin) {
                    when {
                        state.aboutError != null -> {
                            InlineRetry(
                                message = state.aboutError,
                                onRetry = onRetry,
                                tag = "about_server_error",
                            )
                        }
                        state.serverRelease != null -> {
                            Text(
                                text = "Server release: ${state.serverRelease}",
                                style = MaterialTheme.typography.bodyMedium,
                                modifier = Modifier.testTag("about_server_release"),
                            )
                        }
                        state.loading -> {
                            Text(
                                text = "Reading the server release…",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
        }
        Card(modifier = Modifier.fillMaxWidth().testTag("about_licences_card")) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = "Licences",
                    style = MaterialTheme.typography.titleMedium,
                )
                if (licences.libraries.isEmpty()) {
                    Text(
                        text = "The licence list is generated at build time.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("about_licences_empty"),
                    )
                } else {
                    LibrariesContainer(
                        libraries = licences,
                        modifier =
                            Modifier
                                .fillMaxWidth()
                                .height(420.dp)
                                .testTag("about_licences"),
                    )
                }
            }
        }
    }
}

@Composable
private fun InlineRetry(
    message: String,
    onRetry: () -> Unit,
    tag: String,
) {
    Column(
        modifier = Modifier.fillMaxWidth().testTag(tag),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(
            text = message,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
        )
        TextButton(
            onClick = onRetry,
            modifier = Modifier.heightIn(min = 48.dp).testTag("${tag}_retry"),
        ) {
            Text("Retry")
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun AboutScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        AboutScreen(
            state =
                AboutUiState(
                    loading = false,
                    isAdmin = true,
                    session = SessionInfoDto(username = "hugo", role = "admin"),
                    about = AboutDto(release = "2026.12.16"),
                ),
            onRetry = {},
        )
    }
}
