package org.biflok.android.feature.me

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AddAlarm
import androidx.compose.material.icons.outlined.Schedule
import androidx.compose.material3.AssistChip
import androidx.compose.material3.AssistChipDefaults
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Eyebrow
import org.biflok.android.core.ui.HexIcon
import org.biflok.android.core.ui.theme.LocalBiflokColors

/** Ready-made "when" phrases; the server understands the same words a person would say. */
internal val ReminderWhenSuggestions =
    listOf("in 20 minutes", "in 1 hour", "tonight at 20", "tomorrow at 8", "every weekday at 7")

/**
 * The "New reminder" sheet. Biflok reads the "when" in plain words ("tomorrow at 9",
 * "every Sunday at 18") and the sheet echoes back how it understood it before anything is saved.
 */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun NewReminderSheet(
    draft: ReminderDraft,
    onMessageChange: (String) -> Unit,
    onWhenChange: (String) -> Unit,
    onSave: () -> Unit,
    onDismiss: () -> Unit,
) {
    val c = LocalBiflokColors.current
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(
        onDismissRequest = { if (!draft.saving) onDismiss() },
        sheetState = sheetState,
        containerColor = MaterialTheme.colorScheme.surface,
        modifier = Modifier.testTag("new_reminder_sheet"),
    ) {
        Column(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 20.dp)
                    .padding(bottom = 16.dp)
                    .navigationBarsPadding()
                    .imePadding(),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                HexIcon(icon = Icons.Outlined.AddAlarm, size = 44.dp, filled = true)
                Column {
                    Eyebrow("New reminder")
                    Text("What should Biflok remind you of?", style = MaterialTheme.typography.titleMedium)
                }
            }
            OutlinedTextField(
                value = draft.message,
                onValueChange = onMessageChange,
                label = { Text("Remind me to…") },
                placeholder = { Text("Take the bins out") },
                singleLine = false,
                maxLines = 3,
                shape = MaterialTheme.shapes.medium,
                keyboardOptions =
                    KeyboardOptions(
                        capitalization = KeyboardCapitalization.Sentences,
                        imeAction = ImeAction.Next,
                    ),
                modifier = Modifier.fillMaxWidth().testTag("new_reminder_message"),
            )
            OutlinedTextField(
                value = draft.whenText,
                onValueChange = onWhenChange,
                label = { Text("When") },
                placeholder = { Text("tomorrow at 9") },
                singleLine = true,
                shape = MaterialTheme.shapes.medium,
                leadingIcon = { Icon(Icons.Outlined.Schedule, contentDescription = null) },
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                supportingText = {
                    when {
                        draft.preview != null ->
                            Text(
                                draft.preview,
                                color = MaterialTheme.colorScheme.primary,
                                modifier = Modifier.testTag("new_reminder_preview"),
                            )
                        draft.previewError != null -> Text(draft.previewError, color = c.warn)
                        else -> Text("Say it the way you would to Biflok.")
                    }
                },
                modifier = Modifier.fillMaxWidth().testTag("new_reminder_when"),
            )
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                ReminderWhenSuggestions.forEach { phrase ->
                    AssistChip(
                        onClick = { onWhenChange(phrase) },
                        label = { Text(phrase) },
                        colors =
                            AssistChipDefaults.assistChipColors(
                                labelColor = c.muted,
                            ),
                    )
                }
            }
            if (draft.error != null) {
                Text(
                    text = draft.error,
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.testTag("new_reminder_error"),
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                TextButton(onClick = onDismiss, enabled = !draft.saving) { Text("Cancel") }
                Button(
                    onClick = onSave,
                    enabled = draft.canSave,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("new_reminder_save"),
                ) {
                    if (draft.saving) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(18.dp),
                            strokeWidth = 2.dp,
                            color = MaterialTheme.colorScheme.onPrimary,
                        )
                    } else {
                        Text("Set reminder")
                    }
                }
            }
        }
    }
}
