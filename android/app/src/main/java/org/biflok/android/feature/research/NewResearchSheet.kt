package org.biflok.android.feature.research

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.theme.BiflokTheme

const val MAX_RESEARCH_QUESTION = 1000

/** Bottom sheet for a new research question and depth (as the console offers). Nothing is sent here. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NewResearchSheet(
    onDismiss: () -> Unit,
    onSubmit: (question: String, depth: String) -> Unit,
    modifier: Modifier = Modifier,
    initialQuestion: String = "",
    initialDepth: String = DEFAULT_RESEARCH_DEPTH,
    busy: Boolean = false,
    error: String? = null,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var question by rememberSaveable(initialQuestion) { mutableStateOf(initialQuestion) }
    var depth by rememberSaveable(initialDepth) { mutableStateOf(initialDepth) }
    val canSubmit = !busy && question.isNotBlank()

    ModalBottomSheet(
        onDismissRequest = { if (!busy) onDismiss() },
        sheetState = sheetState,
        modifier = modifier,
    ) {
        Column(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp)
                    .padding(bottom = 24.dp)
                    .testTag("new_research_sheet"),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(text = "New research", style = MaterialTheme.typography.titleLarge)
            OutlinedTextField(
                value = question,
                onValueChange = { question = it.take(MAX_RESEARCH_QUESTION) },
                label = { Text("Question") },
                placeholder = { Text("Which heat pumps work best in Danish winters, and what do they cost to run?") },
                enabled = !busy,
                minLines = 3,
                maxLines = 6,
                keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences),
                supportingText = { Text("${question.length}/$MAX_RESEARCH_QUESTION") },
                modifier = Modifier.fillMaxWidth().testTag("research_question"),
            )
            Column(
                modifier = Modifier.fillMaxWidth().selectableGroup(),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    text = "How deep",
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                RESEARCH_DEPTHS.forEach { option ->
                    val chosen = depth == option.id
                    Row(
                        modifier =
                            Modifier
                                .fillMaxWidth()
                                .heightIn(min = 48.dp)
                                .selectable(
                                    selected = chosen,
                                    enabled = !busy,
                                    role = Role.RadioButton,
                                    onClick = { depth = option.id },
                                ).padding(vertical = 4.dp)
                                .testTag("research_depth_${option.id}"),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        RadioButton(
                            selected = chosen,
                            onClick = { depth = option.id },
                            enabled = !busy,
                        )
                        Column(
                            modifier = Modifier.padding(start = 8.dp),
                            verticalArrangement = Arrangement.spacedBy(2.dp),
                        ) {
                            Text(
                                text = option.label,
                                style = MaterialTheme.typography.titleSmall,
                                color =
                                    if (chosen) {
                                        MaterialTheme.colorScheme.primary
                                    } else {
                                        MaterialTheme.colorScheme.onSurface
                                    },
                            )
                            Text(
                                text = option.hint,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
            if (error != null) {
                Text(
                    text = error,
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.testTag("research_sheet_error"),
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedButton(
                    onClick = onDismiss,
                    enabled = !busy,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("research_cancel"),
                ) {
                    Text("Cancel")
                }
                Button(
                    onClick = { onSubmit(question.trim(), depth) },
                    enabled = canSubmit,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("research_submit"),
                ) {
                    Text(if (busy) "Starting…" else "Start research")
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun NewResearchSheetPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        NewResearchSheet(
            onDismiss = {},
            onSubmit = { _, _ -> },
        )
    }
}
