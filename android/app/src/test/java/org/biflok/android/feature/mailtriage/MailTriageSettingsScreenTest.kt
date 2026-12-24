package org.biflok.android.feature.mailtriage

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class MailTriageSettingsScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun loadedState(
        cacheMonths: Int = 6,
        cacheBaseline: Int = 6,
    ): MailTriageSettingsUiState {
        val form = MailTriageProfileForm(name = "Personal mail", mailbox = "me@example.org / INBOX", version = 2)
        return MailTriageSettingsUiState(
            loading = false,
            profiles = listOf(ProfileDto(id = 1, name = "Personal mail", version = 2)),
            selectedId = 1,
            form = form,
            baseline = form,
            cacheMonths = cacheMonths,
            cacheBaseline = cacheBaseline,
        )
    }

    @Test
    fun cacheWindowPrefillsShowsChoicesAndSaves() {
        var selected: Int? = null
        var saves = 0
        var state by mutableStateOf(loadedState(cacheMonths = 24, cacheBaseline = 6))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageSettingsScreen(
                    state = state,
                    onSelectProfile = {},
                    onEdit = {},
                    onRetry = {},
                    onRetryProfile = {},
                    onSave = {},
                    onSelectCacheMonths = { selected = it },
                    onSaveCache = { saves += 1 },
                )
            }
        }

        composeRule.onNodeWithTag("mailtriage_settings").performScrollToNode(hasTestTag("mailtriage_cache_section"))
        composeRule.onNodeWithTag("mailtriage_cache_section").assertExists()
        composeRule.onNodeWithText("Mail cache").assertExists()
        composeRule.onNodeWithText("12 months (default)").assertExists()
        MAIL_CACHE_MONTH_CHOICES.forEach { months ->
            composeRule.onNodeWithTag("mailtriage_cache_$months").assertExists()
        }
        composeRule.onNodeWithTag("mailtriage_cache_save").assertIsEnabled().performClick()
        composeRule.waitForIdle()
        assertEquals(1, saves)

        composeRule.onNodeWithTag("mailtriage_cache_3").performClick()
        composeRule.waitForIdle()
        assertEquals(3, selected)

        // While saving, the choices and save button are disabled and a busy label shows.
        state = state.copy(cacheSaving = true, cacheSaved = false)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_cache_save").assertIsNotEnabled()
        composeRule.onNodeWithTag("mailtriage_cache_3").assertIsNotEnabled()
        composeRule.onNodeWithTag("mailtriage_cache_saving").assertExists()
    }

    @Test
    fun cacheWindowShowsSavedErrorAndWarning() {
        var state by mutableStateOf(loadedState().copy(cacheSaved = true))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageSettingsScreen(
                    state = state,
                    onSelectProfile = {},
                    onEdit = {},
                    onRetry = {},
                    onRetryProfile = {},
                    onSave = {},
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_settings").performScrollToNode(hasTestTag("mailtriage_cache_section"))
        composeRule.onNodeWithTag("mailtriage_cache_saved").assertExists()
        // Nothing changed, so saving the cache window is disabled.
        composeRule.onNodeWithTag("mailtriage_cache_save").assertIsNotEnabled()

        state = state.copy(cacheSaved = false, cacheError = "Input should be 3, 6, 12 or 24")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_cache_error").assertExists()
        composeRule.onNodeWithText("Input should be 3, 6, 12 or 24").assertExists()

        state = state.copy(cacheError = null, cacheWarning = "Could not load the mail cache window.")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_cache_warning").assertExists()
        composeRule.onNodeWithText("Could not load the mail cache window.").assertExists()
    }

    @Test
    fun cacheWindowIsAvailableWithNoProfiles() {
        var selected: Int? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageSettingsScreen(
                    state =
                        MailTriageSettingsUiState(
                            loading = false,
                            profiles = emptyList(),
                            cacheMonths = 12,
                            cacheBaseline = 12,
                        ),
                    onSelectProfile = {},
                    onEdit = {},
                    onRetry = {},
                    onRetryProfile = {},
                    onSave = {},
                    onSelectCacheMonths = { selected = it },
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_settings_empty").assertExists()
        composeRule.onNodeWithTag("mailtriage_settings").performScrollToNode(hasTestTag("mailtriage_cache_section"))
        composeRule.onNodeWithTag("mailtriage_cache_section").assertExists()
        composeRule.onNodeWithTag("mailtriage_settings").performScrollToNode(hasTestTag("mailtriage_notifications_section"))
        composeRule.onNodeWithTag("mailtriage_notifications_section").assertExists()
        composeRule.onNodeWithTag("mailtriage_cache_6").performClick()
        composeRule.waitForIdle()
        assertEquals(6, selected)
    }

    @Test
    fun notificationsToggleRendersDefaultFalseAndInvokesCallback() {
        val changes = mutableListOf<Boolean>()
        var enabled by mutableStateOf(true)
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageSettingsScreen(
                    state = loadedState(),
                    onSelectProfile = {},
                    onEdit = {},
                    onRetry = {},
                    onRetryProfile = {},
                    onSave = {},
                    mailNotifications = enabled,
                    onMailNotificationsChange = {
                        enabled = it
                        changes += it
                    },
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_settings").performScrollToNode(hasTestTag("mailtriage_notifications_section"))
        composeRule.onNodeWithTag("mailtriage_notifications_section").assertExists()
        composeRule.onNodeWithText("Notifications").assertExists()
        composeRule.onNodeWithText("Important mail notifications").assertExists()
        composeRule.onNodeWithText("Send a phone notification when Postmaster flags an important mail.").assertExists()
        composeRule.onNodeWithTag("mail_notifications_toggle").assertIsOn().performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(false), changes)
        composeRule.onNodeWithTag("mail_notifications_toggle").assertIsOff().performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(false, true), changes)
        composeRule.onNodeWithTag("mail_notifications_toggle").assertIsOn()
        // The existing cache and profile sections stay available alongside the notification switch.
        composeRule.onNodeWithTag("mailtriage_settings").performScrollToNode(hasTestTag("mailtriage_cache_section"))
        composeRule.onNodeWithTag("mailtriage_cache_section").assertExists()
        composeRule.onNodeWithTag("mailtriage_settings").performScrollToNode(hasTestTag("mailtriage_settings_behaviour"))
        composeRule.onNodeWithTag("mailtriage_settings_behaviour").assertExists()
    }

    @Test
    fun notificationsToggleStartsOffWhenDisabled() {
        var changes = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageSettingsScreen(
                    state = loadedState(),
                    onSelectProfile = {},
                    onEdit = {},
                    onRetry = {},
                    onRetryProfile = {},
                    onSave = {},
                    mailNotifications = false,
                    onMailNotificationsChange = { changes += 1 },
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_settings").performScrollToNode(hasTestTag("mailtriage_notifications_section"))
        composeRule.onNodeWithTag("mail_notifications_toggle").assertIsOff().performClick()
        composeRule.waitForIdle()
        assertEquals(1, changes)
    }
}
