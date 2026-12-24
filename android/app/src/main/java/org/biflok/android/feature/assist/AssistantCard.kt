package org.biflok.android.feature.assist

import android.app.role.RoleManager
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.provider.Settings
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Assistant
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import org.biflok.android.core.ui.HexIcon
import org.biflok.android.core.ui.HiveCard

internal fun isPhoneAssistant(context: Context): Boolean =
    context.getSystemService(RoleManager::class.java)?.isRoleHeld(RoleManager.ROLE_ASSISTANT) == true

/** Android lets no app ask for the assistant role, so the choice is made on its own page. */
internal fun openAssistantSettings(context: Context) {
    val pages =
        listOf(
            Settings.ACTION_VOICE_INPUT_SETTINGS,
            Settings.ACTION_MANAGE_DEFAULT_APPS_SETTINGS,
            Settings.ACTION_SETTINGS,
        )
    for (page in pages) {
        try {
            context.startActivity(Intent(page))
            return
        } catch (_: ActivityNotFoundException) {
            // Not every phone has every page; try the next, broader one.
        }
    }
}

@Composable
fun AssistantCard(modifier: Modifier = Modifier) {
    val context = LocalContext.current
    var chosen by remember { mutableStateOf(isPhoneAssistant(context)) }
    LifecycleResumeEffect(context) {
        chosen = isPhoneAssistant(context)
        onPauseOrDispose {}
    }
    HiveCard(onClick = { openAssistantSettings(context) }, modifier = modifier.testTag("phone_assistant_card")) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            HexIcon(Icons.Outlined.Assistant, size = 40.dp)
            Column(modifier = Modifier.weight(1f)) {
                Text("Phone assistant", style = MaterialTheme.typography.titleMedium)
                Text(
                    text =
                        if (chosen) {
                            "Biflok is this phone's assistant. Hold the power button or swipe up from a corner to talk."
                        } else {
                            "Make Biflok this phone's assistant: choose it as the digital assistant app."
                        },
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Icon(
                Icons.AutoMirrored.Outlined.KeyboardArrowRight,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}
