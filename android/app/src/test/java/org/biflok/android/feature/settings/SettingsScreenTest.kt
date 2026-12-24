package org.biflok.android.feature.settings

import android.content.Intent
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextReplacement
import com.mikepenz.aboutlibraries.Libs
import com.mikepenz.aboutlibraries.entity.Library
import com.mikepenz.aboutlibraries.entity.License
import org.biflok.android.core.nav.BottomTab
import org.biflok.android.core.nav.consoleIntent
import org.biflok.android.core.nav.consoleUrl
import org.biflok.android.core.settings.NotificationToggles
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class SettingsScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun loadedState(
        isAdmin: Boolean = false,
        serverUrl: String = "https://biflok.example/",
        notifications: NotificationToggles = NotificationToggles(),
        pollIntervalMinutes: Int = 15,
    ): SettingsUiState =
        SettingsUiState(
            serverUrl = serverUrl,
            serverUrlInput = serverUrl,
            appLockEnabled = true,
            notifications = notifications,
            pollIntervalMinutes = pollIntervalMinutes,
            accountLoading = false,
            profile =
                ProfileDto(
                    key = "hugo",
                    displayName = "Hugo",
                    kind = "adult",
                    birthday = "1988-04-12",
                    language = "da",
                    timezone = "Europe/Copenhagen",
                    gender = "male",
                    enabled = true,
                    updatedAt = "2026-12-16T17:00:00Z",
                ),
            displayNameDraft = "Hugo",
            languageDraft = "da",
            preferences =
                PreferencesDto(
                    updatedAt = "2026-12-16T17:00:00Z",
                    preferences =
                        listOf(
                            PreferenceRowDto("language", kotlinx.serialization.json.JsonPrimitive("da")),
                            PreferenceRowDto("units", kotlinx.serialization.json.JsonPrimitive("metric")),
                        ),
                ),
            prefLanguageDraft = "da",
            prefUnitsDraft = "metric",
            assistant =
                AssistantDto(
                    choice = "biflok",
                    options = listOf(AssistantOptionDto("biflok", "Biflok"), AssistantOptionDto("pip", "Pip")),
                ),
            assistantChoiceDraft = "biflok",
            channels =
                ChannelsDto(
                    updatedAt = "2026-12-16T17:00:00Z",
                    channels =
                        listOf(
                            ChannelDto("matrix", "@hugo:matrix.example", enabled = true),
                            ChannelDto("ntfy", "biflok-test-topic", enabled = false),
                        ),
                    notifyEnabled = true,
                ),
            isAdmin = isAdmin,
            desktop =
                if (isAdmin) {
                    DesktopSettings(
                        raw =
                            kotlinx.serialization.json.JsonObject(
                                mapOf(
                                    "enabled" to kotlinx.serialization.json.JsonPrimitive(true),
                                    "remote_enabled" to kotlinx.serialization.json.JsonPrimitive(true),
                                    "max_steps" to kotlinx.serialization.json.JsonPrimitive(25),
                                ),
                            ),
                        dto = DesktopSettingsDto(enabled = true, remoteEnabled = true, maxSteps = 25),
                    )
                } else {
                    null
                },
            desktopRemoteEnabledDraft = true,
            desktopMaxStepsDraft = "25",
        )

    private fun setSettings(
        initial: SettingsUiState,
        onState: (SettingsUiState) -> Unit,
    ) {
        composeRule.setContent {
            var state by remember { mutableStateOf(initial) }
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                SettingsScreen(
                    state = state,
                    onServerUrlChange = { state = state.copy(serverUrlInput = it) },
                    onSaveServerUrl = { onState(state) },
                    onAppLockChange = {
                        state = state.copy(appLockEnabled = it)
                        onState(state)
                    },
                    onNotificationTogglesChange = {
                        state = state.copy(notifications = it)
                        onState(state)
                    },
                    onPollIntervalChange = {
                        state = state.copy(pollIntervalMinutes = it)
                        onState(state)
                    },
                    onRetryAccount = { onState(state) },
                    onDisplayNameChange = { state = state.copy(displayNameDraft = it) },
                    onLanguageChange = { state = state.copy(languageDraft = it) },
                    onSaveProfile = { onState(state) },
                    onPrefLanguageChange = { state = state.copy(prefLanguageDraft = it) },
                    onPrefUnitsChange = { state = state.copy(prefUnitsDraft = it) },
                    onSavePreferences = { onState(state) },
                    onAssistantChoiceChange = { state = state.copy(assistantChoiceDraft = it) },
                    onSaveAssistant = { onState(state) },
                    onRetryDesktop = { onState(state) },
                    onDesktopRemoteEnabledChange = { state = state.copy(desktopRemoteEnabledDraft = it) },
                    onDesktopMaxStepsChange = { state = state.copy(desktopMaxStepsDraft = it) },
                    onRequestDesktopSave = { state = state.copy(desktopConfirmPending = true) },
                    onConfirmDesktopSave = {
                        state = state.copy(desktopConfirmPending = false, desktopMessage = "Desktop settings saved.")
                        onState(state)
                    },
                    onCancelDesktopSave = { state = state.copy(desktopConfirmPending = false) },
                    onOpenConsole = { onState(state.copy(serverUrlMessage = it)) },
                    onOpenAbout = { onState(state.copy(profileMessage = "about")) },
                    isDarkTheme = false,
                )
            }
        }
    }

    @Test
    fun appSettingsTogglesSaveAndThemeStateAreRendered() {
        val events = mutableListOf<String>()
        setSettings(loadedState()) {
            events +=
                listOf(
                    it.serverUrlInput,
                    it.serverUrlMessage,
                    it.profileMessage,
                    it.pollIntervalMinutes,
                    it.assistantChoiceDraft,
                ).joinToString("|")
        }

        composeRule.onNodeWithTag("app_settings_card").assertExists()
        composeRule.onNodeWithText("Follows the system setting (light).").assertExists()
        composeRule.onNodeWithTag("theme_readonly").assertExists()

        composeRule.onNodeWithTag("settings_server_url_field").performScrollTo().performTextReplacement("https://new.example")
        composeRule.onNodeWithTag("settings_save_server_url").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertTrue(events.last().startsWith("https://new.example|"))

        composeRule.onNodeWithTag("app_lock_toggle").performScrollTo().performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("notify_desktop_toggle").performScrollTo().performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("poll_interval_30").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals("30", events.last().split("|")[3])
        composeRule.onNodeWithText("30 min").assertExists()
    }

    @Test
    fun mailNotificationToggleRendersReflectsAndToggles() {
        val toggles = mutableListOf<NotificationToggles>()
        setSettings(loadedState(notifications = NotificationToggles(mail = true))) {
            toggles += it.notifications
        }

        composeRule
            .onNodeWithText("Important mail from Postmaster.")
            .performScrollTo()
            .assertExists()
        composeRule
            .onNodeWithTag("notify_mail_toggle")
            .performScrollTo()
            .assertIsOn()
            .performClick()
        composeRule.waitForIdle()
        assertTrue(!toggles.last().mail)
        composeRule.onNodeWithTag("notify_mail_toggle").assertIsOff().performClick()
        composeRule.waitForIdle()
        assertTrue(toggles.last().mail)
        composeRule.onNodeWithTag("notify_mail_toggle").assertIsOn()
    }

    @Test
    fun accountSectionsSaveAssistantPreferencesAndOpenConsoleAndAbout() {
        val events = mutableListOf<String>()
        setSettings(loadedState()) {
            events += "${it.serverUrlInput}|${it.serverUrlMessage}|${it.profileMessage}|${it.assistantChoiceDraft}"
        }

        composeRule.onNodeWithTag("display_name_field").performScrollTo().performTextReplacement("Hugo Test")
        composeRule.onNodeWithTag("profile_language_field").performScrollTo().performTextReplacement("en")
        composeRule.onNodeWithTag("save_profile_button").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(true, events.last().endsWith("|biflok"))

        composeRule.onNodeWithTag("pref_language_field").performScrollTo().performTextReplacement("en")
        composeRule.onNodeWithTag("pref_units_metric").performScrollTo().performClick()
        composeRule.onNodeWithTag("save_preferences_button").performScrollTo().performClick()
        composeRule.waitForIdle()

        composeRule.onNodeWithTag("assistant_option_pip").performScrollTo().performClick()
        composeRule.onNodeWithTag("save_assistant_button").performScrollTo().performClick()
        composeRule.waitForIdle()

        composeRule.onNodeWithText("matrix: @hugo:matrix.example").assertExists()
        composeRule.onNodeWithText("ntfy: biflok-test-topic (paused)").assertExists()

        composeRule.onNodeWithTag("open_console_button").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertTrue(events.last().startsWith("https://biflok.example/|"))

        composeRule.onNodeWithTag("open_about_button").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertTrue(events.last().contains("|about|"))
    }

    @Test
    fun consoleIntentUsesServerRootUrl() {
        assertEquals("https://biflok.example/", consoleUrl("https://biflok.example"))
        assertEquals("https://biflok.example/", consoleUrl("https://biflok.example/admin/api"))
        assertEquals("https://biflok.example/", consoleUrl("  "))
        val intent = consoleIntent(consoleUrl("https://biflok.example"))
        assertEquals(Intent.ACTION_VIEW, intent.action)
        assertEquals("https://biflok.example/", intent.dataString)
    }

    @Test
    fun accountErrorsShowRetryAndNullStatesRender() {
        val events = mutableListOf<String>()
        val base =
            loadedState().copy(
                profileError = "Forbidden body",
                preferencesError = "Biflok could not be reached. Check the connection and try again.",
                assistantError = "Assistant failed.",
                channelsError = "Bad channels",
                profile = null,
                preferences = null,
                assistant = null,
                channels = null,
            )
        composeRule.setContent {
            var state by remember { mutableStateOf(base) }
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                SettingsScreen(
                    state = state,
                    onServerUrlChange = {},
                    onSaveServerUrl = {},
                    onAppLockChange = {},
                    onNotificationTogglesChange = {},
                    onPollIntervalChange = {},
                    onRetryAccount = {
                        events += "retry"
                        state = base.copy(accountLoading = true)
                    },
                    onDisplayNameChange = {},
                    onLanguageChange = {},
                    onSaveProfile = {},
                    onPrefLanguageChange = {},
                    onPrefUnitsChange = {},
                    onSavePreferences = {},
                    onAssistantChoiceChange = {},
                    onSaveAssistant = {},
                    onRetryDesktop = {},
                    onDesktopRemoteEnabledChange = {},
                    onDesktopMaxStepsChange = {},
                    onRequestDesktopSave = {},
                    onConfirmDesktopSave = {},
                    onCancelDesktopSave = {},
                    onOpenConsole = {},
                    onOpenAbout = {},
                    isDarkTheme = false,
                )
            }
        }
        composeRule.onNodeWithTag("profile_error").performScrollTo().assertExists()
        composeRule.onNodeWithTag("preferences_error").performScrollTo().assertExists()
        composeRule.onNodeWithTag("assistant_error").performScrollTo().assertExists()
        composeRule.onNodeWithTag("channels_error").performScrollTo().assertExists()
        composeRule.onAllNodesWithText("Retry")[0].performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(listOf("retry"), events)
        composeRule.onNodeWithTag("account_loading").assertExists()
    }

    @Test
    fun saveFailuresShowInlineRetry() {
        val state =
            loadedState().copy(
                accountLoading = false,
                preferencesSaveError = "Reload these preferences before saving",
                profileSaveError = "Forbidden body",
                assistantSaveError = "Assistant failed.",
                desktopSaveError = "Desktop failed.",
            )
        var retried = 0
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                SettingsScreen(
                    state = state,
                    onServerUrlChange = {},
                    onSaveServerUrl = {},
                    onAppLockChange = {},
                    onNotificationTogglesChange = {},
                    onPollIntervalChange = {},
                    onRetryAccount = {},
                    onDisplayNameChange = {},
                    onLanguageChange = {},
                    onSaveProfile = { retried += 1 },
                    onPrefLanguageChange = {},
                    onPrefUnitsChange = {},
                    onSavePreferences = { retried += 1 },
                    onAssistantChoiceChange = {},
                    onSaveAssistant = { retried += 1 },
                    onRetryDesktop = {},
                    onDesktopRemoteEnabledChange = {},
                    onDesktopMaxStepsChange = {},
                    onRequestDesktopSave = { retried += 1 },
                    onConfirmDesktopSave = {},
                    onCancelDesktopSave = {},
                    onOpenConsole = {},
                    onOpenAbout = {},
                    isDarkTheme = false,
                )
            }
        }
        composeRule.onNodeWithTag("profile_save_error").performScrollTo().assertExists()
        composeRule.onNodeWithTag("preferences_save_error").performScrollTo().assertExists()
        composeRule.onNodeWithTag("assistant_save_error").performScrollTo().assertExists()
        composeRule.onNodeWithTag("preferences_save_error_retry").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
    }

    @Test
    fun adminDesktopKillSwitchConfirmAndNonAdminHidden() {
        val events = mutableListOf<String>()
        setSettings(loadedState(isAdmin = true)) { events += it.desktopMessage.orEmpty() }

        composeRule.onNodeWithTag("desktop_card").performScrollTo().assertExists()
        composeRule.onNodeWithTag("desktop_remote_toggle").performScrollTo().performClick()
        composeRule.onNodeWithTag("desktop_max_steps_field").performScrollTo().performTextReplacement("30")
        composeRule.onNodeWithTag("desktop_save_button").performScrollTo().performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Change Desktop settings?").assertExists()
        composeRule.onNodeWithText("Phone remote control will be blocked and a turn may take at most 30 steps.").assertExists()
        composeRule.onNodeWithText("Save changes").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("desktop_save_message").performScrollTo().assertExists()
        assertEquals("Desktop settings saved.", events.last())
    }

    @Test
    fun nonAdminNeverSeesDesktopCard() {
        setSettings(loadedState(isAdmin = false)) {}
        composeRule.onNodeWithTag("desktop_card").assertDoesNotExist()
    }

    @Test
    fun unsupportedRemoteFieldIsShownAsDisabledNotice() {
        val state =
            loadedState(isAdmin = true).copy(
                desktop =
                    DesktopSettings(
                        raw =
                            kotlinx.serialization.json.JsonObject(
                                mapOf("max_steps" to kotlinx.serialization.json.JsonPrimitive(25)),
                            ),
                        dto = DesktopSettingsDto(remoteEnabled = null, maxSteps = 25),
                    ),
            )
        setSettings(state) {}
        composeRule.onNodeWithTag("desktop_remote_unsupported").performScrollTo().assertExists()
        composeRule.onNodeWithTag("desktop_remote_toggle").assertDoesNotExist()
        composeRule.onNodeWithText("This server does not expose remote_enabled yet.").assertExists()
    }

    @Test
    fun supportedServerConfirmCopyOmitsUnchangedRemoteSetting() {
        setSettings(loadedState(isAdmin = true)) {}
        composeRule.onNodeWithTag("desktop_max_steps_field").performScrollTo().performTextReplacement("30")
        composeRule.onNodeWithTag("desktop_save_button").performScrollTo().performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Change Desktop settings?").assertExists()
        composeRule.onNodeWithText("A turn may take at most 30 steps.").assertExists()
        composeRule.onNodeWithText("Phone remote control", substring = true).assertDoesNotExist()
    }

    @Test
    fun unsupportedServerConfirmCopyMentionsOnlyMaxSteps() {
        val state =
            loadedState(isAdmin = true).copy(
                desktop =
                    DesktopSettings(
                        raw =
                            kotlinx.serialization.json.JsonObject(
                                mapOf("max_steps" to kotlinx.serialization.json.JsonPrimitive(25)),
                            ),
                        dto = DesktopSettingsDto(remoteEnabled = null, maxSteps = 25),
                    ),
                desktopRemoteEnabledDraft = false,
                desktopMaxStepsDraft = "25",
            )
        setSettings(state) {}
        composeRule.onNodeWithTag("desktop_max_steps_field").performScrollTo().performTextReplacement("30")
        composeRule.onNodeWithTag("desktop_save_button").performScrollTo().performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Change Desktop settings?").assertExists()
        composeRule.onNodeWithText("A turn may take at most 30 steps.").assertExists()
        composeRule.onNodeWithText("Phone remote control", substring = true).assertDoesNotExist()
        composeRule.onNodeWithText("blocked", substring = true).assertDoesNotExist()
    }

    @Test
    fun notFoundSaveErrorShowsMessageAndRetry() {
        var retried = 0
        val state =
            loadedState().copy(
                accountLoading = false,
                profileSaveError = "Not found.",
            )
        setSettings(state) { retried += 1 }
        composeRule.onNodeWithTag("profile_save_error").performScrollTo().assertExists()
        composeRule.onNodeWithText("Not found.").assertExists()
        composeRule.onNodeWithTag("profile_save_error_retry").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
    }

    @Test
    fun aboutScreenShowsVersionSessionServerReleaseAndLicences() {
        val libs =
            Libs(
                libraries =
                    listOf(
                        Library(
                            uniqueId = "com.example:demo",
                            artifactVersion = "1.2.3",
                            name = "Demo Library",
                            description = "A demo dependency",
                            website = "https://example.com",
                            developers = emptyList(),
                            organization = null,
                            scm = null,
                            licenses =
                                setOf(
                                    License(
                                        name = "Apache 2.0",
                                        url = "https://www.apache.org/licenses/LICENSE-2.0",
                                        year = null,
                                        spdxId = "Apache-2.0",
                                        licenseContent = "Licensed under Apache 2.0",
                                        hash = "",
                                    ),
                                ),
                            funding = emptySet(),
                            tag = "",
                            targets = emptySet(),
                        ),
                    ),
                licenses = emptySet(),
            )
        var adminState by
            mutableStateOf(
                AboutUiState(
                    loading = false,
                    isAdmin = true,
                    session = SessionInfoDto("hugo", "admin"),
                    about = AboutDto(release = "2026.12.16"),
                ),
            )
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                AboutScreen(
                    state = adminState,
                    onRetry = {},
                    appVersionName = "0.1.0",
                    appVersionCode = 100,
                    libs = libs,
                )
            }
        }
        composeRule.onNodeWithText("Version 0.1.0 (build 100)").assertExists()
        composeRule.onNodeWithText("Signed in as hugo (admin)").assertExists()
        composeRule.onNodeWithText("Server release: 2026.12.16").assertExists()
        composeRule.onNodeWithTag("about_licences").performScrollTo().assertExists()
        composeRule.onNodeWithText("Demo Library").assertExists()
        composeRule.onNodeWithText("Apache 2.0").assertExists()
        assertEquals(true, adminState.isAdmin)
    }

    @Test
    fun aboutScreenNonAdminHidesServerRelease() {
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                AboutScreen(
                    state =
                        AboutUiState(
                            loading = false,
                            isAdmin = false,
                            session = SessionInfoDto("guest", "viewer"),
                            sessionError = null,
                        ),
                    onRetry = {},
                    appVersionName = "0.1.0",
                    appVersionCode = 100,
                    libs = Libs(emptyList(), emptySet()),
                )
            }
        }
        composeRule.onNodeWithText("Signed in as guest (viewer)").assertExists()
        composeRule.onNodeWithTag("about_server_release").assertDoesNotExist()
        composeRule.onNodeWithTag("about_licences_empty").assertExists()
    }

    @Test
    fun aboutScreenShowsErrorsWithRetry() {
        var retries = 0
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                AboutScreen(
                    state =
                        AboutUiState(
                            loading = false,
                            isAdmin = true,
                            aboutError = "About failed.",
                            sessionError = "Session failed.",
                        ),
                    onRetry = { retries += 1 },
                    appVersionName = "0.1.0",
                    appVersionCode = 100,
                    libs = Libs(emptyList(), emptySet()),
                )
            }
        }
        composeRule.onNodeWithTag("about_session_error").performScrollTo().assertExists()
        composeRule.onNodeWithTag("about_server_error").performScrollTo().assertExists()
        composeRule.onNodeWithText("About failed.").assertExists()
        composeRule.onAllNodesWithText("Retry")[0].performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }

    @Test
    fun bottomBarCardReordersRemovesAndAdds() {
        var chosen by mutableStateOf(BottomTab.DEFAULT)
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BottomBarCard(
                    chosen = chosen,
                    isAdmin = true,
                    onChange = { chosen = it },
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                )
            }
        }
        composeRule.onNodeWithTag("bottom_bar_add_Turns").assertIsNotEnabled()
        composeRule.onNodeWithTag("bottom_bar_remove_Hive").performScrollTo().performClick()
        composeRule.onNodeWithTag("bottom_bar_add_Turns").performScrollTo().performClick()
        composeRule.onNodeWithTag("bottom_bar_up_Turns").performScrollTo().performClick()
        composeRule.runOnIdle {
            assertEquals(listOf(BottomTab.Today, BottomTab.Chat, BottomTab.Turns, BottomTab.Desktop), chosen)
        }
        composeRule.onNodeWithTag("bottom_bar_reset").performScrollTo().performClick()
        composeRule.runOnIdle { assertEquals(BottomTab.DEFAULT, chosen) }
    }
}
