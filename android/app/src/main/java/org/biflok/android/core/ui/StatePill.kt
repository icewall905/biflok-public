package org.biflok.android.core.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors

enum class StatePillTone {
    Idle,
    Working,
    Waiting,
    Failed,
    Info,
    Neutral,
}

@Composable
private fun toneColor(tone: StatePillTone): Color {
    val biflok = LocalBiflokColors.current
    return when (tone) {
        StatePillTone.Idle -> MaterialTheme.colorScheme.onSurfaceVariant
        StatePillTone.Working -> MaterialTheme.colorScheme.primary
        StatePillTone.Waiting -> biflok.warn
        StatePillTone.Failed -> biflok.bad
        StatePillTone.Info -> biflok.info
        StatePillTone.Neutral -> MaterialTheme.colorScheme.onSurfaceVariant
    }
}

@Composable
fun StatePill(
    label: String,
    tone: StatePillTone = StatePillTone.Neutral,
    modifier: Modifier = Modifier,
) {
    val color = toneColor(tone)
    Row(
        modifier =
            modifier
                .clip(CircleShape)
                .background(color.copy(alpha = 0.14f))
                .padding(horizontal = 10.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Box(
            modifier =
                Modifier
                    .size(7.dp)
                    .clip(CircleShape)
                    .background(color),
        )
        Text(
            text = label,
            color = color,
            style = MaterialTheme.typography.labelMedium,
            maxLines = 1,
        )
    }
}

@Preview(showBackground = true)
@Composable
private fun StatePillPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            StatePill(label = "Idle", tone = StatePillTone.Idle)
            StatePill(label = "Working", tone = StatePillTone.Working)
            StatePill(label = "Waiting", tone = StatePillTone.Waiting)
            StatePill(label = "Failed", tone = StatePillTone.Failed)
        }
    }
}
