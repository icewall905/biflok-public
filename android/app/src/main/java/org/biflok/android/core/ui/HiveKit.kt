package org.biflok.android.core.ui

import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Outline
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.theme.LocalBiflokColors
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

/** A hexagon that fills its bounds; [pointyTop] puts a vertex at the top like a comb cell. */
class HexagonShape(
    private val pointyTop: Boolean = true,
    private val cornerFraction: Float = 0.12f,
) : Shape {
    override fun createOutline(
        size: Size,
        layoutDirection: LayoutDirection,
        density: Density,
    ): Outline = Outline.Generic(hexPath(size, pointyTop, cornerFraction))
}

internal fun hexPath(
    size: Size,
    pointyTop: Boolean = true,
    cornerFraction: Float = 0.12f,
): Path {
    val cx = size.width / 2f
    val cy = size.height / 2f
    val r = minOf(size.width, size.height) / 2f
    val start = if (pointyTop) -90.0 else 0.0
    val points =
        (0 until 6).map { i ->
            val a = Math.toRadians(start + 60.0 * i)
            Offset(cx + r * cos(a).toFloat(), cy + r * sin(a).toFloat())
        }
    val path = Path()
    val k = cornerFraction.coerceIn(0f, 0.45f)
    points.forEachIndexed { i, p ->
        val prev = points[(i + 5) % 6]
        val next = points[(i + 1) % 6]
        val a = Offset(p.x + (prev.x - p.x) * k, p.y + (prev.y - p.y) * k)
        val b = Offset(p.x + (next.x - p.x) * k, p.y + (next.y - p.y) * k)
        if (i == 0) path.moveTo(a.x, a.y) else path.lineTo(a.x, a.y)
        path.quadraticTo(p.x, p.y, b.x, b.y)
    }
    path.close()
    return path
}

/** The faint honeycomb texture the console draws behind every page (--comb-texture). */
fun Modifier.honeycombBackground(
    color: Color,
    cell: Dp = 30.dp,
): Modifier =
    drawBehind {
        val r = cell.toPx()
        val w = sqrt(3f) * r
        val h = 1.5f * r
        val stroke = Stroke(width = 1.dp.toPx())
        var row = 0
        var y = -r
        while (y < size.height + r) {
            var x = if (row % 2 == 0) 0f else w / 2f
            x -= w
            while (x < size.width + w) {
                val path = hexPath(Size(2 * r, 2 * r), pointyTop = true, cornerFraction = 0f)
                path.translate(Offset(x - r, y - r))
                drawPath(path, color, style = stroke)
                x += w
            }
            y += h
            row++
        }
    }

/** A soft honey glow behind the top of a screen, like light through comb. */
fun Modifier.honeyGlow(
    color: Color,
    radiusFraction: Float = 0.9f,
): Modifier =
    drawBehind {
        drawRect(
            Brush.radialGradient(
                colors = listOf(color, Color.Transparent),
                center = Offset(size.width * 0.85f, 0f),
                radius = size.width * radiusFraction,
            ),
        )
    }

/** Gold edge brush used on honeycomb shapes (--gold-edge). */
@Composable
fun goldEdgeBrush(): Brush {
    val c = LocalBiflokColors.current
    return Brush.linearGradient(listOf(c.goldHi, c.gold, c.goldLo, c.gold))
}

/**
 * The Biflok mark: a honey comb cell holding the five bars of a voice meter, as in the console's
 * sidebar. With [animated] the bars breathe, which is the console's loading state.
 */
@Composable
fun BiflokMark(
    modifier: Modifier = Modifier,
    size: Dp = 32.dp,
    animated: Boolean = false,
) {
    val c = LocalBiflokColors.current
    val honey = MaterialTheme.colorScheme.primary
    val ink = MaterialTheme.colorScheme.onPrimary
    val phase =
        if (animated) {
            val t = rememberInfiniteTransition(label = "mark")
            val v by t.animateFloat(
                initialValue = 0f,
                targetValue = 1f,
                animationSpec = infiniteRepeatable(tween(1100), RepeatMode.Restart),
                label = "meter",
            )
            v
        } else {
            -1f
        }
    Canvas(modifier = modifier.size(size)) {
        val hex = hexPath(this.size, pointyTop = true, cornerFraction = 0.16f)
        drawPath(hex, Brush.linearGradient(listOf(c.goldHi, honey, c.gold, c.goldLo)))
        val heights = floatArrayOf(0.20f, 0.33f, 0.48f, 0.33f, 0.20f)
        val barW = this.size.width * 0.07f
        val gap = this.size.width * 0.055f
        val total = barW * 5 + gap * 4
        var x = (this.size.width - total) / 2f
        heights.forEachIndexed { i, base ->
            val scale =
                if (phase < 0f) {
                    1f
                } else {
                    val local = ((phase - i * 0.11f) % 1f + 1f) % 1f
                    0.55f + 0.45f * kotlin.math.abs(cos(local * Math.PI).toFloat())
                }
            val h = this.size.height * base * scale
            drawRoundRect(
                color = ink,
                topLeft = Offset(x, (this.size.height - h) / 2f),
                size = Size(barW, h),
                cornerRadius = CornerRadius(barW / 2f),
            )
            x += barW + gap
        }
    }
}

/** A comb cell holding an icon: the console's "live" emblem for quick actions and menus. */
@Composable
fun HexIcon(
    icon: ImageVector,
    modifier: Modifier = Modifier,
    size: Dp = 44.dp,
    tint: Color = MaterialTheme.colorScheme.primary,
    filled: Boolean = false,
) {
    val shape = HexagonShape(cornerFraction = 0.18f)
    Box(
        modifier =
            modifier
                .size(size)
                .clip(shape)
                .background(if (filled) tint else tint.copy(alpha = 0.14f))
                .border(BorderStroke(1.dp, tint.copy(alpha = if (filled) 0f else 0.35f)), shape),
        contentAlignment = Alignment.Center,
    ) {
        Icon(
            imageVector = icon,
            contentDescription = null,
            tint = if (filled) MaterialTheme.colorScheme.onPrimary else tint,
            modifier = Modifier.size(size * 0.46f),
        )
    }
}

/**
 * The console's panel: surface fill, one hairline edge and generous corners. [highlight] gives it
 * the gold edge the console reserves for the live or primary thing on screen.
 */
@Composable
fun HiveCard(
    modifier: Modifier = Modifier,
    onClick: (() -> Unit)? = null,
    highlight: Boolean = false,
    contentPadding: Dp = 16.dp,
    content: @Composable ColumnScope.() -> Unit,
) {
    val c = LocalBiflokColors.current
    val shape = MaterialTheme.shapes.large
    val border =
        if (highlight) {
            BorderStroke(1.dp, goldEdgeBrush())
        } else {
            BorderStroke(1.dp, c.line)
        }
    val inner: @Composable () -> Unit = {
        Column(
            modifier = Modifier.fillMaxWidth().padding(contentPadding),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            content = content,
        )
    }
    if (onClick != null) {
        Surface(
            onClick = onClick,
            modifier = modifier.fillMaxWidth(),
            shape = shape,
            color = MaterialTheme.colorScheme.surface,
            border = border,
            content = inner,
        )
    } else {
        Surface(
            modifier = modifier.fillMaxWidth(),
            shape = shape,
            color = MaterialTheme.colorScheme.surface,
            border = border,
            content = inner,
        )
    }
}

/** A small uppercase eyebrow over a heading, as on the console's section titles. */
@Composable
fun Eyebrow(
    text: String,
    modifier: Modifier = Modifier,
    color: Color = MaterialTheme.colorScheme.primary,
) {
    Text(
        text = text.uppercase(),
        style = MaterialTheme.typography.labelSmall,
        color = color,
        modifier = modifier,
    )
}

/** A section title with an optional trailing action ("See all"). */
@Composable
fun SectionTitle(
    title: String,
    modifier: Modifier = Modifier,
    icon: ImageVector? = null,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
    trailing: (@Composable RowScope.() -> Unit)? = null,
) {
    Row(
        modifier = modifier.fillMaxWidth().heightIn(min = 32.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (icon != null) {
            Icon(
                imageVector = icon,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.primary,
                modifier = Modifier.size(18.dp),
            )
        }
        Text(
            text = title,
            style = MaterialTheme.typography.titleMedium,
            modifier = Modifier.weight(1f),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        trailing?.invoke(this)
        if (actionLabel != null && onAction != null) {
            Text(
                text = actionLabel,
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.primary,
                modifier =
                    Modifier
                        .clip(CircleShape)
                        .clickable(role = Role.Button, onClick = onAction)
                        .padding(horizontal = 10.dp, vertical = 6.dp),
            )
        }
    }
}

/** A round count badge in honey. */
@Composable
fun CountBadge(
    count: Int,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier =
            modifier
                .heightIn(min = 20.dp)
                .clip(CircleShape)
                .background(MaterialTheme.colorScheme.primary)
                .padding(horizontal = 7.dp, vertical = 1.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = if (count > 99) "99+" else count.toString(),
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onPrimary,
        )
    }
}
