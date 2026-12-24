package org.biflok.android.feature.settings

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.settings.NotificationToggles
import org.biflok.android.feature.auth.AuthUser
import org.biflok.android.feature.auth.SessionState
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

private class FakeSettingsRepository : SettingsDataSource {
    var profileResult: Outcome<ProfileDto> =
        Outcome.Ok(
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
        )
    var savedProfileResult: Outcome<ProfileDto>? = null
    var preferencesResult: Outcome<PreferencesDto> =
        Outcome.Ok(
            PreferencesDto(
                updatedAt = "2026-12-16T17:00:00Z",
                preferences =
                    listOf(
                        PreferenceRowDto("language", JsonPrimitive("da")),
                        PreferenceRowDto("units", JsonPrimitive("metric")),
                    ),
            ),
        )
    var savedPreferencesResult: Outcome<PreferencesUpdateResponse> =
        Outcome.Ok(PreferencesUpdateResponse("2026-12-16T17:05:00Z"))
    var assistantResult: Outcome<AssistantDto> =
        Outcome.Ok(
            AssistantDto(
                choice = "biflok",
                options = listOf(AssistantOptionDto("biflok", "Biflok"), AssistantOptionDto("pip", "Pip")),
            ),
        )
    var savedAssistantResult: Outcome<AssistantChoiceResponse> =
        Outcome.Ok(AssistantChoiceResponse("pip"))
    var channelsResult: Outcome<ChannelsDto> =
        Outcome.Ok(
            ChannelsDto(
                updatedAt = "2026-12-16T17:00:00Z",
                channels = listOf(ChannelDto("matrix", "@hugo:matrix.example", enabled = true)),
                notifyEnabled = true,
            ),
        )
    var desktopResult: Outcome<DesktopSettings> =
        Outcome.Ok(
            DesktopSettings(
                raw =
                    JsonObject(
                        mapOf(
                            "enabled" to JsonPrimitive(true),
                            "remote_enabled" to JsonPrimitive(true),
                            "max_steps" to JsonPrimitive(25),
                            "observe_min_seconds" to JsonPrimitive(20),
                        ),
                    ),
                dto = DesktopSettingsDto(enabled = true, remoteEnabled = true, maxSteps = 25),
            ),
        )
    var desktopSaveResult: Outcome<DesktopSettings> =
        Outcome.Ok(
            DesktopSettings(
                raw = JsonObject(mapOf("remote_enabled" to JsonPrimitive(false), "max_steps" to JsonPrimitive(30))),
                dto = DesktopSettingsDto(remoteEnabled = false, maxSteps = 30),
            ),
        )
    var sessionResult: Outcome<SessionInfoDto> = Outcome.Ok(SessionInfoDto("hugo", "admin"))
    var aboutResult: Outcome<AboutDto> = Outcome.Ok(AboutDto(release = "2026.12.16"))

    var loadProfileCalls = 0
    var loadPreferencesCalls = 0
    var loadAssistantCalls = 0
    var loadChannelsCalls = 0
    var loadDesktopCalls = 0
    var loadSessionCalls = 0
    var loadAboutCalls = 0
    var saveDesktopCalls = 0
    var saveProfileCalls = 0
    var savePreferencesCalls = 0
    var saveAssistantCalls = 0
    var lastProfileRequest: ProfileUpdateRequest? = null
    var lastPreferencesRequest: PreferencesUpdateRequest? = null
    var lastAssistantChoice: String? = null
    var lastDesktopRemote: Boolean? = null
    var lastDesktopMaxSteps: Int? = null
    var lastLoadAboutAdmin: Boolean? = null

    override suspend fun loadProfile(): Outcome<ProfileDto> {
        loadProfileCalls += 1
        return profileResult
    }

    override suspend fun saveProfile(request: ProfileUpdateRequest): Outcome<ProfileDto> {
        saveProfileCalls += 1
        lastProfileRequest = request
        return savedProfileResult
            ?: Outcome.Ok(
                ProfileDto(
                    displayName = request.displayName,
                    kind = request.kind,
                    birthday = request.birthday,
                    language = request.language,
                    timezone = request.timezone,
                    gender = request.gender,
                    enabled = request.enabled,
                    updatedAt = "2026-12-16T17:05:00Z",
                ),
            )
    }

    override suspend fun loadPreferences(): Outcome<PreferencesDto> {
        loadPreferencesCalls += 1
        return preferencesResult
    }

    override suspend fun savePreferences(request: PreferencesUpdateRequest): Outcome<PreferencesUpdateResponse> {
        savePreferencesCalls += 1
        lastPreferencesRequest = request
        return savedPreferencesResult
    }

    override suspend fun loadAssistant(): Outcome<AssistantDto> {
        loadAssistantCalls += 1
        return assistantResult
    }

    override suspend fun saveAssistantChoice(choice: String): Outcome<AssistantChoiceResponse> {
        saveAssistantCalls += 1
        lastAssistantChoice = choice
        return savedAssistantResult
    }

    override suspend fun loadChannels(): Outcome<ChannelsDto> {
        loadChannelsCalls += 1
        return channelsResult
    }

    override suspend fun loadDesktopSettings(isAdmin: Boolean): Outcome<DesktopSettings> {
        loadDesktopCalls += 1
        if (!isAdmin) return Outcome.Err(ApiError.Forbidden("admin only"))
        return desktopResult
    }

    override suspend fun saveDesktopSettings(
        current: DesktopSettings,
        remoteEnabled: Boolean?,
        maxSteps: Int,
        isAdmin: Boolean,
    ): Outcome<DesktopSettings> {
        saveDesktopCalls += 1
        lastDesktopRemote = remoteEnabled
        lastDesktopMaxSteps = maxSteps
        if (!isAdmin) return Outcome.Err(ApiError.Forbidden("admin only"))
        return desktopSaveResult
    }

    override suspend fun loadSession(): Outcome<SessionInfoDto> {
        loadSessionCalls += 1
        return sessionResult
    }

    override suspend fun loadAbout(isAdmin: Boolean): Outcome<AboutDto> {
        loadAboutCalls += 1
        lastLoadAboutAdmin = isAdmin
        if (!isAdmin) return Outcome.Err(ApiError.Forbidden("admin only"))
        return aboutResult
    }
}

private class SharedRevisionSettingsRepository : SettingsDataSource by FakeSettingsRepository() {
    companion object {
        const val INITIAL = "2026-12-16T17:00:00Z"
    }

    var revision = INITIAL
    private var tick = 0
    var storedDisplayName = "Hugo"
    var storedProfileLanguage = "da"
    var storedPrefLanguage = "da"
    var storedPrefUnits = "metric"
    val profileRevisions = mutableListOf<String>()
    val preferencesRevisions = mutableListOf<String>()

    fun advanceRevision(): String {
        tick += 1
        revision = "2026-12-16T17:0$tick:00Z"
        return revision
    }

    private fun profileDto(): ProfileDto =
        ProfileDto(
            key = "hugo",
            displayName = storedDisplayName,
            kind = "adult",
            birthday = "1988-04-12",
            language = storedProfileLanguage,
            timezone = "Europe/Copenhagen",
            gender = "male",
            enabled = true,
            updatedAt = revision,
        )

    private fun prefRow(
        key: String,
        value: String,
    ): PreferenceRowDto = PreferenceRowDto(key = key, value = if (value.isEmpty()) null else JsonPrimitive(value))

    private fun preferencesDto(): PreferencesDto =
        PreferencesDto(
            updatedAt = revision,
            preferences =
                listOf(
                    prefRow("language", storedPrefLanguage),
                    prefRow("units", storedPrefUnits),
                ),
        )

    override suspend fun loadProfile(): Outcome<ProfileDto> = Outcome.Ok(profileDto())

    override suspend fun saveProfile(request: ProfileUpdateRequest): Outcome<ProfileDto> {
        profileRevisions += request.updatedAt
        if (request.updatedAt != revision) {
            return Outcome.Err(ApiError.Conflict("Reload this profile before saving", null))
        }
        advanceRevision()
        storedDisplayName = request.displayName
        storedProfileLanguage = request.language.orEmpty()
        return Outcome.Ok(profileDto())
    }

    override suspend fun loadPreferences(): Outcome<PreferencesDto> = Outcome.Ok(preferencesDto())

    override suspend fun savePreferences(request: PreferencesUpdateRequest): Outcome<PreferencesUpdateResponse> {
        preferencesRevisions += request.updatedAt
        if (request.updatedAt != revision) {
            return Outcome.Err(ApiError.Conflict("Reload these preferences before saving", null))
        }
        advanceRevision()
        storedPrefLanguage =
            (request.values["language"] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull.orEmpty()
        storedPrefUnits =
            (request.values["units"] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull.orEmpty()
        return Outcome.Ok(PreferencesUpdateResponse(revision))
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
class SettingsViewModelTest {
    private lateinit var harness: SettingsTestHarness
    private val dispatcher = UnconfinedTestDispatcher()

    @Before
    fun setUp() {
        harness = SettingsTestHarness()
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        harness.close()
        Thread.sleep(50)
        Dispatchers.resetMain()
    }

    private fun adminSession(): MutableStateFlow<SessionState> = MutableStateFlow(SessionState.SignedIn(AuthUser("hugo", "admin")))

    private fun viewerSession(): MutableStateFlow<SessionState> = MutableStateFlow(SessionState.SignedIn(AuthUser("guest", "viewer")))

    private fun waitFor(condition: () -> Boolean) {
        val deadline = System.currentTimeMillis() + 5_000
        while (!condition()) {
            if (System.currentTimeMillis() > deadline) error("Timed out waiting for state")
            Thread.sleep(10)
        }
    }

    @Test
    fun appSettingsLoadAndChangesPersistInDataStore() {
        val repo = FakeSettingsRepository()
        val vm = SettingsViewModel(harness.settings, repo, viewerSession())
        waitFor { vm.uiState.value.serverUrl == "https://biflok.example" }
        assertTrue(vm.uiState.value.appLockEnabled)
        assertEquals(15, vm.uiState.value.pollIntervalMinutes)
        assertTrue(vm.uiState.value.notifications.desktop)
        assertTrue(vm.uiState.value.notifications.mail)
        assertTrue(vm.uiState.value.themeReadOnly)

        vm.onServerUrlChange("https://not a url")
        vm.saveServerUrl()
        assertEquals(
            "Enter a valid server URL, like https://biflok.example.",
            vm.uiState.value.serverUrlError,
        )

        vm.onServerUrlChange("http://192.0.2.166:5992/")
        vm.saveServerUrl()
        assertNull(vm.uiState.value.serverUrlError)
        assertNotNull(vm.uiState.value.serverUrlMessage)
        vm.setAppLockEnabled(false)
        vm.setNotificationToggles(NotificationToggles(desktop = false, mail = false, reminders = false))
        vm.setPollIntervalMinutes(30)
        vm.setPollIntervalMinutes(45)

        waitFor { vm.uiState.value.serverUrl == "http://192.0.2.166:5992" }
        waitFor { !vm.uiState.value.appLockEnabled }
        waitFor { !vm.uiState.value.notifications.desktop }
        waitFor { vm.uiState.value.pollIntervalMinutes == 30 }
        assertFalse(vm.uiState.value.notifications.mail)
        assertFalse(vm.uiState.value.notifications.reminders)
        assertTrue(vm.uiState.value.notifications.mentions)
        runBlocking {
            assertEquals("http://192.0.2.166:5992", harness.settings.serverUrl.first())
            assertFalse(harness.settings.appLockEnabled.first())
            assertEquals(30, harness.settings.pollIntervalMinutes.first())
            val toggles = harness.settings.notificationToggles.first()
            assertFalse(toggles.desktop)
            assertFalse(toggles.mail)
            assertTrue(toggles.mentions)
            assertFalse(toggles.reminders)
        }

        // A fresh ViewModel sees the persisted values from the same DataStore.
        val second = SettingsViewModel(harness.settings, FakeSettingsRepository(), viewerSession())
        waitFor { second.uiState.value.serverUrl == "http://192.0.2.166:5992" }
        waitFor { !second.uiState.value.appLockEnabled }
        waitFor { second.uiState.value.pollIntervalMinutes == 30 }
        waitFor { !second.uiState.value.notifications.desktop }
        assertFalse(second.uiState.value.notifications.mail)
        assertEquals("http://192.0.2.166:5992", second.uiState.value.serverUrlInput)
        assertEquals(30, second.uiState.value.pollIntervalMinutes)
    }

    @Test
    fun accountLoadsAndSavesProfilePreferencesAndAssistant() {
        val repo = FakeSettingsRepository()
        val vm = SettingsViewModel(harness.settings, repo, viewerSession())
        waitFor { !vm.uiState.value.accountLoading }
        val loaded = vm.uiState.value
        assertEquals("Hugo", loaded.displayNameDraft)
        assertEquals("da", loaded.languageDraft)
        assertEquals("da", loaded.prefLanguageDraft)
        assertEquals("metric", loaded.prefUnitsDraft)
        assertEquals("biflok", loaded.assistantChoiceDraft)
        assertEquals(1, loaded.channels?.channels?.size)
        assertEquals(1, repo.loadProfileCalls)
        assertEquals(1, repo.loadPreferencesCalls)
        assertEquals(1, repo.loadAssistantCalls)
        assertEquals(1, repo.loadChannelsCalls)
        assertEquals(0, repo.loadDesktopCalls)

        vm.onDisplayNameChange("  Hugo Test  ")
        vm.onLanguageChange("en")
        vm.saveProfile()
        waitFor { vm.uiState.value.profileMessage == "Profile saved." }
        val profileRequest = requireNotNull(repo.lastProfileRequest)
        assertEquals("Hugo Test", profileRequest.displayName)
        assertEquals("en", profileRequest.language)
        assertEquals("adult", profileRequest.kind)
        assertEquals("1988-04-12", profileRequest.birthday)
        assertEquals("Europe/Copenhagen", profileRequest.timezone)
        assertEquals("male", profileRequest.gender)
        assertTrue(profileRequest.enabled)
        assertEquals("2026-12-16T17:00:00Z", profileRequest.updatedAt)
        val afterProfileSave = vm.uiState.value
        assertEquals("Hugo Test", afterProfileSave.profile?.displayName)

        vm.onPrefLanguageChange("en")
        vm.onPrefUnitsChange("")
        vm.savePreferences()
        waitFor { vm.uiState.value.preferencesMessage == "Preferences saved." }
        val prefRequest = requireNotNull(repo.lastPreferencesRequest)
        assertEquals("2026-12-16T17:05:00Z", prefRequest.updatedAt)
        assertEquals(JsonPrimitive("en"), prefRequest.values["language"])
        assertEquals(JsonNull, prefRequest.values["units"])
        val afterPreferencesSave = vm.uiState.value
        assertEquals("2026-12-16T17:05:00Z", afterPreferencesSave.preferences?.updatedAt)
        assertEquals("en", afterPreferencesSave.preferences?.valueOf("language"))
        assertNull(afterPreferencesSave.preferences?.valueOf("units"))

        vm.onAssistantChoiceChange("pip")
        vm.saveAssistant()
        waitFor { vm.uiState.value.assistantMessage == "Assistant updated." }
        assertEquals("pip", repo.lastAssistantChoice)
        val afterAssistantSave = vm.uiState.value
        assertEquals("pip", afterAssistantSave.assistant?.choice)
        assertEquals("pip", vm.uiState.value.assistantChoiceDraft)
    }

    @Test
    fun profileAndPreferencesSavesShareFreshRevisionInBothOrders() {
        val repo = SharedRevisionSettingsRepository()
        val vm = SettingsViewModel(harness.settings, repo, viewerSession())
        waitFor { !vm.uiState.value.accountLoading }
        vm.onDisplayNameChange("Hugo Test")
        vm.saveProfile()
        waitFor { vm.uiState.value.profileMessage == "Profile saved." }
        val afterProfile = repo.revision
        assertTrue(afterProfile != SharedRevisionSettingsRepository.INITIAL)
        val profileState = vm.uiState.value
        assertEquals(afterProfile, profileState.profile?.updatedAt)
        assertEquals(afterProfile, profileState.preferences?.updatedAt)

        vm.onPrefLanguageChange("en")
        vm.onPrefUnitsChange("imperial")
        vm.savePreferences()
        waitFor { vm.uiState.value.preferencesMessage == "Preferences saved." }
        assertNull(vm.uiState.value.preferencesSaveError)
        assertEquals(listOf(SharedRevisionSettingsRepository.INITIAL), repo.profileRevisions)
        assertEquals(listOf(afterProfile), repo.preferencesRevisions)
        val afterPreferences = repo.revision
        val preferencesState = vm.uiState.value
        assertEquals(afterPreferences, preferencesState.preferences?.updatedAt)
        assertEquals(afterPreferences, preferencesState.profile?.updatedAt)

        val reverseRepo = SharedRevisionSettingsRepository()
        val reverseVm = SettingsViewModel(harness.settings, reverseRepo, viewerSession())
        waitFor { !reverseVm.uiState.value.accountLoading }
        reverseVm.onPrefLanguageChange("en")
        reverseVm.savePreferences()
        waitFor { reverseVm.uiState.value.preferencesMessage == "Preferences saved." }
        assertNull(reverseVm.uiState.value.preferencesSaveError)
        val afterFirstPreferences = reverseRepo.revision
        val reverseState = reverseVm.uiState.value
        assertEquals(afterFirstPreferences, reverseState.profile?.updatedAt)

        reverseVm.onDisplayNameChange("Hugo Test")
        reverseVm.saveProfile()
        waitFor { reverseVm.uiState.value.profileMessage == "Profile saved." }
        assertNull(reverseVm.uiState.value.profileSaveError)
        assertEquals(listOf(SharedRevisionSettingsRepository.INITIAL), reverseRepo.preferencesRevisions)
        assertEquals(listOf(afterFirstPreferences), reverseRepo.profileRevisions)
    }

    @Test
    fun preferencesDraftsAreNormalizedAfterSave() {
        val repo = FakeSettingsRepository()
        val vm = SettingsViewModel(harness.settings, repo, viewerSession())
        waitFor { !vm.uiState.value.accountLoading }
        vm.onPrefLanguageChange("  en  ")
        vm.onPrefUnitsChange("  metric  ")
        vm.savePreferences()
        waitFor { vm.uiState.value.preferencesMessage == "Preferences saved." }
        val request = requireNotNull(repo.lastPreferencesRequest)
        assertEquals(JsonPrimitive("en"), request.values["language"])
        assertEquals(JsonPrimitive("metric"), request.values["units"])
        val afterSave = vm.uiState.value
        assertEquals("en", afterSave.prefLanguageDraft)
        assertEquals("metric", afterSave.prefUnitsDraft)
        assertEquals("en", afterSave.preferences?.valueOf("language"))
        assertEquals("metric", afterSave.preferences?.valueOf("units"))
        assertNull(afterSave.preferencesSaveError)
    }

    @Test
    fun profileConflictReloadsRevisionKeepsDraftsAndRetrySucceeds() {
        val repo = SharedRevisionSettingsRepository()
        val vm = SettingsViewModel(harness.settings, repo, viewerSession())
        waitFor { !vm.uiState.value.accountLoading }
        repo.storedDisplayName = "Changed Elsewhere"
        val freshRevision = repo.advanceRevision()

        vm.onDisplayNameChange("Hugo Draft")
        vm.onLanguageChange("en")
        vm.saveProfile()
        waitFor { vm.uiState.value.profileSaveError == "Reload this profile before saving" }
        assertEquals(listOf(SharedRevisionSettingsRepository.INITIAL), repo.profileRevisions)
        val conflicted = vm.uiState.value
        assertEquals("Hugo Draft", conflicted.displayNameDraft)
        assertEquals("en", conflicted.languageDraft)
        assertEquals(freshRevision, conflicted.profile?.updatedAt)
        assertEquals(freshRevision, conflicted.preferences?.updatedAt)

        vm.saveProfile()
        waitFor { vm.uiState.value.profileMessage == "Profile saved." }
        assertNull(vm.uiState.value.profileSaveError)
        assertEquals(listOf(SharedRevisionSettingsRepository.INITIAL, freshRevision), repo.profileRevisions)
        val retried = vm.uiState.value
        assertEquals("Hugo Draft", retried.profile?.displayName)
        assertEquals("Hugo Draft", retried.displayNameDraft)
    }

    @Test
    fun preferencesConflictReloadsRevisionKeepsDraftsAndRetrySucceeds() {
        val repo = SharedRevisionSettingsRepository()
        val vm = SettingsViewModel(harness.settings, repo, viewerSession())
        waitFor { !vm.uiState.value.accountLoading }
        repo.storedPrefLanguage = "fr"
        val freshRevision = repo.advanceRevision()

        vm.onPrefLanguageChange("  en  ")
        vm.onPrefUnitsChange("imperial")
        vm.savePreferences()
        waitFor { vm.uiState.value.preferencesSaveError == "Reload these preferences before saving" }
        assertEquals(listOf(SharedRevisionSettingsRepository.INITIAL), repo.preferencesRevisions)
        val conflicted = vm.uiState.value
        assertEquals("  en  ", conflicted.prefLanguageDraft)
        assertEquals("imperial", conflicted.prefUnitsDraft)
        assertEquals(freshRevision, conflicted.preferences?.updatedAt)
        assertEquals(freshRevision, conflicted.profile?.updatedAt)

        vm.savePreferences()
        waitFor { vm.uiState.value.preferencesMessage == "Preferences saved." }
        assertNull(vm.uiState.value.preferencesSaveError)
        assertEquals(listOf(SharedRevisionSettingsRepository.INITIAL, freshRevision), repo.preferencesRevisions)
        val retried = vm.uiState.value
        assertEquals("en", retried.prefLanguageDraft)
        assertEquals("imperial", retried.prefUnitsDraft)
        assertEquals("en", retried.preferences?.valueOf("language"))
        assertEquals("imperial", retried.preferences?.valueOf("units"))
    }

    @Test
    fun errorsMapAndShowRetryForEveryAccountSection() {
        val repo = FakeSettingsRepository()
        repo.profileResult = Outcome.Err(ApiError.Forbidden("Ask an administrator to change these parts of your profile."))
        repo.preferencesResult = Outcome.Err(ApiError.Offline)
        repo.assistantResult = Outcome.Err(ApiError.Server("Assistant failed.", "trace-9"))
        repo.channelsResult = Outcome.Err(ApiError.Validation("Bad channels"))
        val vm = SettingsViewModel(harness.settings, repo, viewerSession())
        waitFor { !vm.uiState.value.accountLoading }
        assertEquals(
            "Ask an administrator to change these parts of your profile.",
            vm.uiState.value.profileError,
        )
        assertEquals(ApiError.UNREACHABLE_MESSAGE, vm.uiState.value.preferencesError)
        assertEquals("Assistant failed.", vm.uiState.value.assistantError)
        assertEquals("Bad channels", vm.uiState.value.channelsError)
        assertNull(vm.uiState.value.profile)
        assertNull(vm.uiState.value.channels)

        // 403/409/422/500/offline all surface through displayMessage on save.
        val errors =
            listOf(
                ApiError.Forbidden("Forbidden body") to "Forbidden body",
                ApiError.NotFound to "Not found.",
                ApiError.Conflict("Reload this profile before saving", null) to "Reload this profile before saving",
                ApiError.Validation("Choose a valid timezone") to "Choose a valid timezone",
                ApiError.Server("The server had a problem.", "trace-1") to "The server had a problem.",
                ApiError.Offline to ApiError.UNREACHABLE_MESSAGE,
            )
        repo.profileResult = FakeSettingsRepository().profileResult
        vm.retryAccount()
        waitFor { !vm.uiState.value.accountLoading }
        waitFor { vm.uiState.value.profile != null }
        for ((error, expected) in errors) {
            repo.savedProfileResult = Outcome.Err(error)
            vm.saveProfile()
            waitFor { vm.uiState.value.profileSaveError == expected }
            repo.savedProfileResult = null
        }
        repo.savedProfileResult = null
        vm.saveProfile()
        waitFor { vm.uiState.value.profileMessage == "Profile saved." }
        assertNull(vm.uiState.value.profileSaveError)
    }

    @Test
    fun adminToggleRequiresConfirmAndNonAdminNeverCallsAdminMethods() {
        val repo = FakeSettingsRepository()
        val session = viewerSession()
        val vm = SettingsViewModel(harness.settings, repo, session)
        waitFor { !vm.uiState.value.accountLoading }
        assertFalse(vm.uiState.value.isAdmin)
        assertEquals(0, repo.loadDesktopCalls)
        assertNull(vm.uiState.value.desktop)
        vm.requestDesktopSave()
        vm.confirmDesktopSave()
        assertEquals(0, repo.saveDesktopCalls)
        assertFalse(vm.uiState.value.desktopConfirmPending)

        session.value = SessionState.SignedIn(AuthUser("hugo", "admin"))
        waitFor { vm.uiState.value.desktop != null }
        assertTrue(vm.uiState.value.isAdmin)
        assertEquals(1, repo.loadDesktopCalls)
        assertEquals(true, vm.uiState.value.desktopRemoteEnabledDraft)
        assertEquals("25", vm.uiState.value.desktopMaxStepsDraft)

        vm.onDesktopMaxStepsChange("99")
        vm.requestDesktopSave()
        assertFalse(vm.uiState.value.desktopConfirmPending)
        assertEquals(
            "Max steps must be between 1 and 60.",
            vm.uiState.value.desktopSaveError,
        )
        assertEquals(0, repo.saveDesktopCalls)

        vm.onDesktopMaxStepsChange("30")
        vm.onDesktopRemoteEnabledChange(false)
        vm.requestDesktopSave()
        assertTrue(vm.uiState.value.desktopConfirmPending)
        assertEquals(0, repo.saveDesktopCalls)
        vm.cancelDesktopSave()
        assertFalse(vm.uiState.value.desktopConfirmPending)

        vm.requestDesktopSave()
        vm.confirmDesktopSave()
        waitFor { vm.uiState.value.desktopMessage == "Desktop settings saved." }
        assertFalse(vm.uiState.value.desktopConfirmPending)
        assertEquals(1, repo.saveDesktopCalls)
        assertEquals(false, repo.lastDesktopRemote)
        assertEquals(30, repo.lastDesktopMaxSteps)
        assertEquals(false, vm.uiState.value.desktopRemoteEnabledDraft)
        assertEquals("30", vm.uiState.value.desktopMaxStepsDraft)

        // Turning admin off clears the desktop card state and stops further admin writes.
        session.value = SessionState.SignedOut
        waitFor { !vm.uiState.value.isAdmin }
        assertNull(vm.uiState.value.desktop)
        vm.requestDesktopSave()
        vm.confirmDesktopSave()
        assertEquals(1, repo.saveDesktopCalls)
    }

    @Test
    fun desktopSaveAndLoadErrorsAreShownWithRetry() {
        val repo = FakeSettingsRepository()
        repo.desktopResult = Outcome.Err(ApiError.Forbidden("Only admins"))
        val vm = SettingsViewModel(harness.settings, repo, adminSession())
        waitFor { vm.uiState.value.desktopError == "Only admins" }
        assertNull(vm.uiState.value.desktop)

        repo.desktopResult =
            FakeSettingsRepository().desktopResult
        vm.retryDesktop()
        waitFor { vm.uiState.value.desktop != null }
        assertNull(vm.uiState.value.desktopError)

        repo.desktopSaveResult = Outcome.Err(ApiError.Offline)
        vm.onDesktopMaxStepsChange("40")
        vm.requestDesktopSave()
        vm.confirmDesktopSave()
        waitFor { vm.uiState.value.desktopSaveError == ApiError.UNREACHABLE_MESSAGE }
        assertFalse(vm.uiState.value.desktopConfirmPending)
    }

    @Test
    fun oldServerDesktopSupportsMaxStepsOnlyAfterConfirm() {
        val repo = FakeSettingsRepository()
        repo.desktopResult =
            Outcome.Ok(
                DesktopSettings(
                    raw = JsonObject(mapOf("max_steps" to JsonPrimitive(25))),
                    dto = DesktopSettingsDto(remoteEnabled = null, maxSteps = 25),
                ),
            )
        val vm = SettingsViewModel(harness.settings, repo, adminSession())
        waitFor { vm.uiState.value.desktop != null }
        val oldDesktop = vm.uiState.value.desktop!!
        assertFalse(oldDesktop.supportsRemoteSwitch)
        vm.onDesktopMaxStepsChange("35")
        vm.requestDesktopSave()
        assertTrue(vm.uiState.value.desktopConfirmPending)
        vm.confirmDesktopSave()
        waitFor { vm.uiState.value.desktopMessage == "Desktop settings saved." }
        assertNull(repo.lastDesktopRemote)
        assertEquals(35, repo.lastDesktopMaxSteps)
        assertEquals(1, repo.saveDesktopCalls)
    }

    @Test
    fun aboutViewModelLoadsSessionAndAdminAboutOnly() {
        val adminRepo = FakeSettingsRepository()
        val adminVm = AboutViewModel(adminRepo, isAdmin = true)
        waitFor { !adminVm.uiState.value.loading }
        assertTrue(adminVm.uiState.value.isAdmin)
        val adminState = adminVm.uiState.value
        assertEquals("hugo", adminState.session?.username)
        assertEquals("2026.12.16", adminState.serverRelease)
        assertEquals(1, adminRepo.loadSessionCalls)
        assertEquals(1, adminRepo.loadAboutCalls)
        assertEquals(true, adminRepo.lastLoadAboutAdmin)

        val viewerRepo = FakeSettingsRepository()
        val viewerVm = AboutViewModel(viewerRepo, isAdmin = false)
        waitFor { !viewerVm.uiState.value.loading }
        assertFalse(viewerVm.uiState.value.isAdmin)
        val viewerState = viewerVm.uiState.value
        assertEquals("hugo", viewerState.session?.username)
        assertNull(viewerState.serverRelease)
        assertEquals(1, viewerRepo.loadSessionCalls)
        assertEquals(0, viewerRepo.loadAboutCalls)

        val failingRepo = FakeSettingsRepository()
        failingRepo.aboutResult = Outcome.Err(ApiError.Server("About failed.", "trace-2"))
        val failingVm = AboutViewModel(failingRepo, isAdmin = true)
        waitFor { !failingVm.uiState.value.loading }
        assertEquals("About failed.", failingVm.uiState.value.aboutError)
        assertNull(failingVm.uiState.value.serverRelease)
        failingRepo.aboutResult = Outcome.Ok(AboutDto(release = "2026.12.17"))
        failingVm.retry()
        waitFor { failingVm.uiState.value.serverRelease == "2026.12.17" }
        assertNull(failingVm.uiState.value.aboutError)
    }
}
