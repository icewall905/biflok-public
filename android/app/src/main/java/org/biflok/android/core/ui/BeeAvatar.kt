package org.biflok.android.core.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import org.biflok.android.core.ui.theme.BiflokBronze
import org.biflok.android.core.ui.theme.BiflokCream
import org.biflok.android.core.ui.theme.BiflokHive
import org.biflok.android.core.ui.theme.BiflokHoney
import org.biflok.android.core.ui.theme.BiflokTeal
import org.biflok.android.core.ui.theme.BiflokTheme

private val NamedBeeAccents =
    mapOf(
        "honey" to BiflokHoney,
        "bronze" to BiflokBronze,
        "teal" to BiflokTeal,
        "cream" to BiflokCream,
        "hive" to BiflokHive,
    )

fun beeAccentColor(accent: String?): Color {
    val raw = accent?.trim().orEmpty()
    if (raw.isEmpty()) return BiflokHoney
    NamedBeeAccents[raw.lowercase()]?.let { return it }
    parseHexColor(raw)?.let { return it }
    return BiflokHoney
}

fun parseHexColor(raw: String): Color? {
    val hex = raw.trim().removePrefix("#")
    val expanded =
        when (hex.length) {
            3 -> hex.map { "$it$it" }.joinToString("")
            6, 8 -> hex
            else -> return null
        }
    val value = expanded.toLongOrNull(16) ?: return null
    val argb =
        if (expanded.length == 6) {
            (0xFF000000L or value).toInt()
        } else {
            value.toInt()
        }
    return Color(argb)
}

private val LibraryPortrait = Regex("[a-z0-9][a-z0-9-]{0,63}")

fun resolveAvatarUrl(
    avatarUrl: String?,
    serverOrigin: String?,
): String? {
    val raw = avatarUrl?.trim().orEmpty()
    if (raw.isEmpty()) return null
    if (raw.startsWith("http://") || raw.startsWith("https://")) return raw
    val origin = serverOrigin?.trim()?.trimEnd('/').orEmpty()
    if (origin.isEmpty()) return null
    // The server names a bee's portrait by its id in the avatar library, such as "s2-01".
    if (LibraryPortrait.matches(raw)) return "$origin/avatars/bees/$raw.webp"
    return if (raw.startsWith("/")) "$origin$raw" else "$origin/$raw"
}

private fun initialFor(name: String): String {
    val first = name.trim().firstOrNull() ?: return "?"
    return first.uppercaseChar().toString()
}

@Composable
fun BeeAvatar(
    name: String,
    avatarUrl: String?,
    accent: String?,
    serverOrigin: String?,
    modifier: Modifier = Modifier,
    size: Dp = 40.dp,
) {
    val resolvedUrl = remember(avatarUrl, serverOrigin) { resolveAvatarUrl(avatarUrl, serverOrigin) }
    var imageFailed by remember(resolvedUrl) { mutableStateOf(resolvedUrl == null) }
    val fallbackColor = remember(accent) { beeAccentColor(accent) }
    val initial = remember(name) { initialFor(name) }
    val label = "$name avatar"
    val shape = remember { HexagonShape(cornerFraction = 0.16f) }

    Box(
        modifier =
            modifier
                .size(size)
                .clip(shape)
                .semantics(mergeDescendants = true) { contentDescription = label },
        contentAlignment = Alignment.Center,
    ) {
        Box(
            modifier =
                Modifier
                    .matchParentSize()
                    .background(fallbackColor, shape),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                text = initial,
                color = if (fallbackColor.luminance() > 0.2f) Color(0xFF1A1003) else Color(0xFFFFF1D2),
                style = MaterialTheme.typography.titleMedium,
            )
        }
        if (resolvedUrl != null && !imageFailed) {
            AsyncImage(
                model = resolvedUrl,
                contentDescription = null,
                modifier = Modifier.matchParentSize().clip(shape),
                contentScale = ContentScale.Crop,
                onError = { imageFailed = true },
            )
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun BeeAvatarPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        BeeAvatar(
            name = "Bumble",
            avatarUrl = null,
            accent = "honey",
            serverOrigin = "https://biflok.example",
            size = 56.dp,
        )
    }
}
