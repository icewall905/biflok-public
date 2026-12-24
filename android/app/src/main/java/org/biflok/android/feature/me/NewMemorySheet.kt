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
import androidx.compose.material.icons.outlined.Psychology
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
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
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.Eyebrow
import org.biflok.android.core.ui.HexIcon

/** Memory kinds the server accepts (memory.MemoryCategory), with the words the console uses. */
internal val MemoryCategories =
    listOf(
        "fact" to "Fact",
        "preference" to "Preference",
        "event" to "Event",
        "routine" to "Routine",
    )

/** "Remember something": tell Biflok one thing to keep, the way "remember that…" does by voice. */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun NewMemorySheet(
    draft: MemoryDraft,
    onChange: (content: String, category: String) -> Unit,
    onSave: () -> Unit,
    onDismiss: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = { if (!draft.saving) onDismiss() },
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = MaterialTheme.colorScheme.surface,
        modifier = Modifier.testTag("new_memory_sheet"),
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
                HexIcon(icon = Icons.Outlined.Psychology, size = 44.dp, filled = true)
                Column {
                    Eyebrow("Remember")
                    Text("What should Biflok keep in mind?", style = MaterialTheme.typography.titleMedium)
                }
            }
            OutlinedTextField(
                value = draft.content,
                onValueChange = { onChange(it, draft.category) },
                label = { Text("Remember that…") },
                placeholder = { Text("I take my coffee black") },
                minLines = 2,
                maxLines = 5,
                shape = MaterialTheme.shapes.medium,
                keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences),
                modifier = Modifier.fillMaxWidth().testTag("new_memory_content"),
            )
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                MemoryCategories.forEach { (key, label) ->
                    FilterChip(
                        selected = draft.category == key,
                        onClick = { onChange(draft.content, key) },
                        label = { Text(label) },
                        modifier = Modifier.testTag("new_memory_category_$key"),
                    )
                }
            }
            if (draft.error != null) {
                Text(draft.error, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium)
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End),
            ) {
                TextButton(onClick = onDismiss, enabled = !draft.saving) { Text("Cancel") }
                Button(
                    onClick = onSave,
                    enabled = draft.canSave,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("new_memory_save"),
                ) {
                    if (draft.saving) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(18.dp),
                            strokeWidth = 2.dp,
                            color = MaterialTheme.colorScheme.onPrimary,
                        )
                    } else {
                        Text("Remember")
                    }
                }
            }
        }
    }
}
