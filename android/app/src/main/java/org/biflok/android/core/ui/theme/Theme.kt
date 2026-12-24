package org.biflok.android.core.ui.theme

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.biflok.android.R

// Biflok brand constants shared across themes (web/src/style.css --biflok-*).
val BiflokHoney = Color(0xFFEAB353)
val BiflokBronze = Color(0xFFB67A32)
val BiflokTeal = Color(0xFF43C9BA)
val BiflokHive = Color(0xFF0E0C09)
val BiflokCream = Color(0xFFFFF1D2)

// Dark theme tokens from web/src/style.css :root (Hive Noir).
private val DarkBg = BiflokHive
private val DarkSurface = Color(0xFF17140E)
private val DarkRaised = Color(0xFF211C13)
private val DarkSunken = Color(0xFF090806)
private val DarkLine = Color(0xFF3A3122)
private val DarkLineStrong = Color(0xFF8F7B55)
private val DarkText = BiflokCream
private val DarkMuted = Color(0xFFD8C9A8)
private val DarkFaint = Color(0xFFB8A783)
private val DarkAccent = Color(0xFFF2B53A)
private val DarkAccentInk = Color(0xFF1A1003)
private val DarkFocus = Color(0xFFFFD978)
private val DarkOk = Color(0xFF89D4A8)
private val DarkBad = Color(0xFFFFA29D)
private val DarkWarn = Color(0xFFFFA85C)
private val DarkInfo = BiflokTeal
private val DarkField = Color(0xFF120F0A)

// Light theme tokens from web/src/style.css :root[data-theme="light"].
private val LightBg = Color(0xFFFAF8F2)
private val LightSurface = Color(0xFFFFFCF5)
private val LightRaised = Color(0xFFF4EEDF)
private val LightSunken = Color(0xFFF0E7D5)
private val LightLine = Color(0xFFDDD2BB)
private val LightLineStrong = Color(0xFF6A7773)
private val LightText = Color(0xFF153034)
private val LightMuted = Color(0xFF435959)
private val LightFaint = Color(0xFF506160)
private val LightAccent = Color(0xFF81500E)
private val LightAccentInk = Color(0xFFFFFFFF)
private val LightFocus = Color(0xFF14635C)
private val LightOk = Color(0xFF196444)
private val LightBad = Color(0xFF9E292B)
private val LightWarn = Color(0xFF794409)
private val LightInfo = Color(0xFF14635C)
private val LightField = Color(0xFFFFFFFF)

@Immutable
data class BiflokColors(
    val accentInk: Color,
    val focus: Color,
    val field: Color,
    val ok: Color,
    val warn: Color,
    val bad: Color,
    val info: Color,
    val line: Color,
    val lineStrong: Color,
    val raised: Color,
    val sunken: Color,
    val muted: Color,
    val faint: Color,
    val goldHi: Color = Color(0xFFFCE7A8),
    val gold: Color = Color(0xFFE0A83A),
    val goldLo: Color = Color(0xFF8A5A14),
    val surface: Color = Color(0xFF17140E),
    val isDark: Boolean = true,
)

val BiflokDarkColors =
    BiflokColors(
        accentInk = DarkAccentInk,
        focus = DarkFocus,
        field = DarkField,
        ok = DarkOk,
        warn = DarkWarn,
        bad = DarkBad,
        info = DarkInfo,
        line = DarkLine,
        lineStrong = DarkLineStrong,
        raised = DarkRaised,
        sunken = DarkSunken,
        muted = DarkMuted,
        faint = DarkFaint,
    )

val BiflokLightColors =
    BiflokColors(
        accentInk = LightAccentInk,
        focus = LightFocus,
        field = LightField,
        ok = LightOk,
        warn = LightWarn,
        bad = LightBad,
        info = LightInfo,
        line = LightLine,
        lineStrong = LightLineStrong,
        raised = LightRaised,
        sunken = LightSunken,
        muted = LightMuted,
        faint = LightFaint,
        goldHi = Color(0xFFE9C56A),
        gold = Color(0xFFB47B1E),
        goldLo = Color(0xFF6E470C),
        surface = LightSurface,
        isDark = false,
    )

val LocalBiflokColors = staticCompositionLocalOf { BiflokDarkColors }

private fun softTint(
    foreground: Color,
    background: Color,
    fraction: Float,
): Color = foreground.copy(alpha = fraction).compositeWith(background)

private fun Color.compositeWith(background: Color): Color =
    Color(
        red = red * alpha + background.red * (1f - alpha),
        green = green * alpha + background.green * (1f - alpha),
        blue = blue * alpha + background.blue * (1f - alpha),
        alpha = 1f,
    )

val BiflokLightColorScheme: ColorScheme =
    lightColorScheme(
        primary = LightAccent,
        onPrimary = LightAccentInk,
        primaryContainer = softTint(LightAccent, LightSurface, 0.10f),
        onPrimaryContainer = LightAccent,
        secondary = LightInfo,
        onSecondary = Color.White,
        secondaryContainer = softTint(LightInfo, LightSurface, 0.10f),
        onSecondaryContainer = LightInfo,
        tertiary = LightWarn,
        onTertiary = Color.White,
        tertiaryContainer = softTint(LightWarn, LightSurface, 0.10f),
        onTertiaryContainer = LightWarn,
        background = LightBg,
        onBackground = LightText,
        surface = LightSurface,
        onSurface = LightText,
        surfaceVariant = LightRaised,
        onSurfaceVariant = LightMuted,
        surfaceTint = LightAccent,
        surfaceDim = LightSunken,
        surfaceBright = LightField,
        surfaceContainerLowest = LightField,
        surfaceContainerLow = LightSurface,
        surfaceContainer = LightSurface,
        surfaceContainerHigh = LightRaised,
        surfaceContainerHighest = softTint(LightLine, LightRaised, 0.45f),
        inverseSurface = DarkBg,
        inverseOnSurface = DarkText,
        inversePrimary = DarkAccent,
        error = LightBad,
        onError = Color.White,
        errorContainer = softTint(LightBad, LightSurface, 0.10f),
        onErrorContainer = LightBad,
        outline = LightLineStrong,
        outlineVariant = LightLine,
        scrim = Color.Black,
    )

val BiflokDarkColorScheme: ColorScheme =
    darkColorScheme(
        primary = DarkAccent,
        onPrimary = DarkAccentInk,
        primaryContainer = softTint(DarkAccent, DarkSurface, 0.13f),
        onPrimaryContainer = DarkAccent,
        secondary = DarkInfo,
        onSecondary = DarkBg,
        secondaryContainer = softTint(DarkInfo, DarkSurface, 0.09f),
        onSecondaryContainer = DarkInfo,
        tertiary = DarkWarn,
        onTertiary = DarkBg,
        tertiaryContainer = softTint(DarkWarn, DarkSurface, 0.13f),
        onTertiaryContainer = DarkWarn,
        background = DarkBg,
        onBackground = DarkText,
        surface = DarkSurface,
        onSurface = DarkText,
        surfaceVariant = DarkRaised,
        onSurfaceVariant = DarkMuted,
        surfaceTint = DarkAccent,
        // Cards, menus, sheets and the navigation bar use these; left out, they fall back to
        // Material's grey-violet baseline, which clashes with the hive palette.
        surfaceDim = DarkSunken,
        surfaceBright = Color(0xFF2B2418),
        surfaceContainerLowest = DarkSunken,
        surfaceContainerLow = Color(0xFF130F0A),
        surfaceContainer = DarkSurface,
        surfaceContainerHigh = DarkRaised,
        surfaceContainerHighest = Color(0xFF2A2318),
        inverseSurface = LightBg,
        inverseOnSurface = LightText,
        inversePrimary = LightAccent,
        error = DarkBad,
        onError = DarkBg,
        errorContainer = softTint(DarkBad, DarkSurface, 0.13f),
        onErrorContainer = DarkBad,
        outline = DarkLineStrong,
        outlineVariant = DarkLine,
        scrim = Color.Black,
    )

private val RethinkSans =
    FontFamily(
        Font(R.font.rethink_sans_regular, FontWeight.Normal),
        Font(R.font.rethink_sans_medium, FontWeight.Medium),
        Font(R.font.rethink_sans_semibold, FontWeight.SemiBold),
        Font(R.font.rethink_sans_bold, FontWeight.Bold),
        Font(R.font.rethink_sans_extrabold, FontWeight.ExtraBold),
    )

private fun style(
    size: Int,
    line: Int,
    weight: FontWeight,
    tracking: Double = 0.0,
): TextStyle =
    TextStyle(
        fontFamily = RethinkSans,
        fontWeight = weight,
        fontSize = size.sp,
        lineHeight = line.sp,
        letterSpacing = tracking.sp,
    )

/** Rethink Sans, the console's face (web/src/style.css --sans), tightened for headings. */
val BiflokTypography =
    Typography(
        displayLarge = style(48, 54, FontWeight.ExtraBold, -1.2),
        displayMedium = style(40, 46, FontWeight.ExtraBold, -1.0),
        displaySmall = style(34, 40, FontWeight.Bold, -0.8),
        headlineLarge = style(30, 36, FontWeight.Bold, -0.6),
        headlineMedium = style(26, 32, FontWeight.Bold, -0.5),
        headlineSmall = style(22, 28, FontWeight.Bold, -0.35),
        titleLarge = style(19, 25, FontWeight.Bold, -0.25),
        titleMedium = style(16, 22, FontWeight.SemiBold, -0.1),
        titleSmall = style(14, 20, FontWeight.SemiBold),
        bodyLarge = style(16, 23, FontWeight.Normal),
        bodyMedium = style(14, 20, FontWeight.Normal),
        bodySmall = style(12, 17, FontWeight.Normal, 0.1),
        labelLarge = style(14, 20, FontWeight.SemiBold),
        labelMedium = style(12, 16, FontWeight.SemiBold, 0.2),
        labelSmall = style(11, 14, FontWeight.SemiBold, 0.4),
    )

/** Soft, generous corners; small chips stay pill-shaped through CircleShape at the call site. */
val BiflokShapes =
    Shapes(
        extraSmall = RoundedCornerShape(8.dp),
        small = RoundedCornerShape(12.dp),
        medium = RoundedCornerShape(18.dp),
        large = RoundedCornerShape(24.dp),
        extraLarge = RoundedCornerShape(30.dp),
    )

/**
 * Biflok's own palette always: Material You's wallpaper colours would replace the honey with
 * whatever the phone's wallpaper suggests, so [dynamicColor] is off unless a caller asks for it.
 */
@Composable
fun BiflokTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    dynamicColor: Boolean = false,
    content: @Composable () -> Unit,
) {
    val colorScheme =
        when {
            dynamicColor && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> {
                val context = LocalContext.current
                if (darkTheme) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
            }
            darkTheme -> BiflokDarkColorScheme
            else -> BiflokLightColorScheme
        }
    val biflokColors = if (darkTheme) BiflokDarkColors else BiflokLightColors
    CompositionLocalProvider(LocalBiflokColors provides biflokColors) {
        MaterialTheme(
            colorScheme = colorScheme,
            typography = BiflokTypography,
            shapes = BiflokShapes,
            content = content,
        )
    }
}
