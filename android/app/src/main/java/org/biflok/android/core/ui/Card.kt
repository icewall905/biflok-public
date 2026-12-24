package org.biflok.android.core.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.material3.CardColors
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedCard
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.theme.LocalBiflokColors

/**
 * Biflok's card, a drop-in for Material's: the console's panel (surface fill, one hairline edge,
 * generous corners, no shadow). A tinted [colors] container keeps a matching tinted edge.
 */
@Composable
fun Card(
    modifier: Modifier = Modifier,
    onClick: (() -> Unit)? = null,
    enabled: Boolean = true,
    shape: Shape = MaterialTheme.shapes.large,
    colors: CardColors? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val line = LocalBiflokColors.current.line
    val surface = MaterialTheme.colorScheme.surface
    val resolved =
        colors ?: CardDefaults.outlinedCardColors(
            containerColor = surface,
            contentColor = MaterialTheme.colorScheme.onSurface,
        )
    val tinted = colors != null && resolved.containerColor != surface
    val border = BorderStroke(1.dp, if (tinted) resolved.contentColor.copy(alpha = 0.25f) else line)
    if (onClick != null) {
        OutlinedCard(
            onClick = onClick,
            modifier = modifier,
            enabled = enabled,
            shape = shape,
            colors = resolved,
            border = border,
            content = content,
        )
    } else {
        OutlinedCard(
            modifier = modifier,
            shape = shape,
            colors = resolved,
            border = border,
            content = content,
        )
    }
}
