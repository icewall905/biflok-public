package org.biflok.android.core.ui

import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.test.junit4.createComposeRule
import org.biflok.android.core.ui.theme.BiflokDarkColorScheme
import org.biflok.android.core.ui.theme.BiflokLightColorScheme
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class ThemeTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun brandPaletteMatchesConsoleTokens() {
        assertEquals(Color(0xFF81500E), BiflokLightColorScheme.primary)
        assertEquals(Color(0xFFFAF8F2), BiflokLightColorScheme.background)
        assertEquals(Color(0xFF153034), BiflokLightColorScheme.onSurface)
        assertEquals(Color(0xFFF2B53A), BiflokDarkColorScheme.primary)
        assertEquals(Color(0xFF0E0C09), BiflokDarkColorScheme.background)
        assertEquals(Color(0xFFFFF1D2), BiflokDarkColorScheme.onSurface)
    }

    @Test
    fun themeProvidesBrandSchemeWhenDynamicColourIsOff() {
        var lightPrimary: Color? = null
        var darkPrimary: Color? = null
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                lightPrimary = MaterialTheme.colorScheme.primary
            }
            BiflokTheme(darkTheme = true, dynamicColor = false) {
                darkPrimary = MaterialTheme.colorScheme.primary
            }
        }
        composeRule.waitForIdle()
        assertEquals(Color(0xFF81500E), lightPrimary)
        assertEquals(Color(0xFFF2B53A), darkPrimary)
    }

    @Test
    fun dynamicColourBypassesBrandFallbackOnAndroid12Plus() {
        var lightScheme: ColorScheme? = null
        var darkScheme: ColorScheme? = null
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = true) {
                lightScheme = MaterialTheme.colorScheme
            }
            BiflokTheme(darkTheme = true, dynamicColor = true) {
                darkScheme = MaterialTheme.colorScheme
            }
        }
        composeRule.waitForIdle()
        assertNotEquals(BiflokLightColorScheme, requireNotNull(lightScheme))
        assertNotEquals(BiflokDarkColorScheme, requireNotNull(darkScheme))
    }

    @Test
    fun theAppUsesTheBrandPaletteByDefaultWithBrandCards() {
        var dark: ColorScheme? = null
        composeRule.setContent {
            BiflokTheme(darkTheme = true) {
                dark = MaterialTheme.colorScheme
            }
        }
        composeRule.waitForIdle()
        val scheme = requireNotNull(dark)
        assertEquals(Color(0xFFF2B53A), scheme.primary)
        // Cards and the navigation bar: hive browns, not Material's grey-violet baseline.
        assertEquals(Color(0xFF17140E), scheme.surfaceContainer)
        assertEquals(Color(0xFF211C13), scheme.surfaceContainerHigh)
    }
}
