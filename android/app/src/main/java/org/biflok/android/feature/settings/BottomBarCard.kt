package org.biflok.android.feature.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ArrowDownward
import androidx.compose.material.icons.outlined.ArrowUpward
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Card
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import org.biflok.android.core.nav.BottomTab

/** Settings › Bottom bar: which screens are in the bar and in what order. Changes apply at once. */
@Composable
internal fun BottomBarCard(
    chosen: List<BottomTab>,
    isAdmin: Boolean,
    onChange: (List<BottomTab>) -> Unit,
    modifier: Modifier = Modifier,
) {
    val available = BottomTab.available(isAdmin)
    val shown = chosen.filter { it in available }
    val full = shown.size >= BottomTab.MAX_CHOSEN
    Card(modifier = modifier.fillMaxWidth().testTag("bottom_bar_card")) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(text = "Bottom bar", style = MaterialTheme.typography.titleMedium)
            Text(
                text = "Up to ${BottomTab.MAX_CHOSEN} screens, first one on the left. The rest are under More.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            shown.forEachIndexed { index, tab ->
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(imageVector = tab.icon, contentDescription = null)
                    Text(
                        text = tab.label,
                        style = MaterialTheme.typography.bodyLarge,
                        modifier = Modifier.weight(1f).padding(start = 12.dp),
                    )
                    IconButton(
                        onClick = { onChange(shown.moved(index, index - 1)) },
                        enabled = index > 0,
                        modifier = Modifier.testTag("bottom_bar_up_${tab.name}"),
                    ) {
                        Icon(Icons.Outlined.ArrowUpward, contentDescription = "Move ${tab.label} earlier")
                    }
                    IconButton(
                        onClick = { onChange(shown.moved(index, index + 1)) },
                        enabled = index < shown.lastIndex,
                        modifier = Modifier.testTag("bottom_bar_down_${tab.name}"),
                    ) {
                        Icon(Icons.Outlined.ArrowDownward, contentDescription = "Move ${tab.label} later")
                    }
                    IconButton(
                        onClick = { onChange(shown - tab) },
                        enabled = shown.size > 1,
                        modifier = Modifier.testTag("bottom_bar_remove_${tab.name}"),
                    ) {
                        Icon(Icons.Outlined.Close, contentDescription = "Remove ${tab.label} from the bar")
                    }
                }
            }
            Text(
                text = if (full) "Remove one to add another" else "Add",
                style = MaterialTheme.typography.titleSmall,
            )
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                (available - shown.toSet()).forEach { tab ->
                    AssistChip(
                        onClick = { onChange(shown + tab) },
                        enabled = !full,
                        label = { Text(tab.label) },
                        leadingIcon = { Icon(imageVector = tab.icon, contentDescription = null) },
                        modifier = Modifier.heightIn(min = 48.dp).testTag("bottom_bar_add_${tab.name}"),
                    )
                }
            }
            TextButton(
                onClick = { onChange(BottomTab.DEFAULT) },
                enabled = shown != BottomTab.DEFAULT,
                modifier = Modifier.heightIn(min = 48.dp).testTag("bottom_bar_reset"),
            ) {
                Text("Reset to default")
            }
        }
    }
}

private fun List<BottomTab>.moved(
    from: Int,
    to: Int,
): List<BottomTab> = toMutableList().apply { add(to, removeAt(from)) }
