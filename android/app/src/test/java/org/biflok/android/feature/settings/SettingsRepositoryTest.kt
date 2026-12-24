package org.biflok.android.feature.settings

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.TimeUnit

class SettingsRepositoryTest {
    private lateinit var harness: SettingsTestHarness
    private lateinit var repository: SettingsRepository

    @Before
    fun setUp() {
        harness = SettingsTestHarness()
        repository = harness.repository()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    private fun requestBody(request: mockwebserver3.RecordedRequest): JsonObject =
        BiflokJson.parseToJsonElement(request.body!!.utf8()).jsonObject

    @Test
    fun profileLoadsAndSavesFullUpdateShape() =
        runBlocking {
            harness.enqueueFixture("profile.json")
            val loaded = (repository.loadProfile() as Outcome.Ok).value
            assertEquals("hugo", loaded.key)
            assertEquals("Hugo", loaded.displayName)
            assertEquals("adult", loaded.kind)
            assertEquals("da", loaded.language)
            assertEquals("Europe/Copenhagen", loaded.timezone)
            assertEquals("2026-12-16T17:00:00Z", loaded.updatedAt)
            val getRequest = harness.takeRequest()
            assertEquals("GET", getRequest.method)
            assertEquals("/admin/api/me/profile", getRequest.url.encodedPath)

            harness.enqueueFixture("profile_updated.json")
            val save =
                ProfileUpdateRequest(
                    displayName = "Hugo Test",
                    kind = loaded.kind,
                    birthday = loaded.birthday,
                    language = "en",
                    timezone = loaded.timezone,
                    gender = loaded.gender,
                    enabled = loaded.enabled,
                    updatedAt = loaded.updatedAt!!,
                )
            val saved = (repository.saveProfile(save) as Outcome.Ok).value
            assertEquals("Hugo Test", saved.displayName)
            assertEquals("en", saved.language)
            val putRequest = harness.takeRequest()
            assertEquals("PUT", putRequest.method)
            assertEquals("/admin/api/me/profile", putRequest.url.encodedPath)
            val body = requestBody(putRequest)
            assertEquals(
                setOf(
                    "display_name",
                    "kind",
                    "birthday",
                    "language",
                    "timezone",
                    "gender",
                    "enabled",
                    "updated_at",
                ),
                body.keys,
            )
            assertEquals(JsonPrimitive("Hugo Test"), body["display_name"])
            assertEquals(JsonPrimitive("en"), body["language"])
            assertEquals(JsonPrimitive("adult"), body["kind"])
            assertEquals(JsonPrimitive("1988-04-12"), body["birthday"])
            assertEquals(JsonPrimitive("Europe/Copenhagen"), body["timezone"])
            assertEquals(JsonPrimitive("male"), body["gender"])
            assertEquals(JsonPrimitive(true), body["enabled"])
            assertEquals(JsonPrimitive("2026-12-16T17:00:00Z"), body["updated_at"])
            assertFalse(body.containsKey("key"))
        }

    @Test
    fun preferencesLoadAndPutOnlyExpectedKeys() =
        runBlocking {
            harness.enqueueFixture("preferences.json")
            val loaded = (repository.loadPreferences() as Outcome.Ok).value
            assertEquals("2026-12-16T17:00:00Z", loaded.updatedAt)
            assertEquals("da", loaded.valueOf("language"))
            assertEquals("metric", loaded.valueOf("units"))
            assertEquals(2, loaded.preferences.size)
            val getRequest = harness.takeRequest()
            assertEquals("GET", getRequest.method)
            assertEquals("/admin/api/me/preferences", getRequest.url.encodedPath)

            harness.enqueueFixture("preferences_update.json")
            val values =
                JsonObject(
                    mapOf(
                        "language" to JsonPrimitive("en"),
                        "units" to JsonNull,
                    ),
                )
            val saved =
                (
                    repository.savePreferences(
                        PreferencesUpdateRequest(loaded.updatedAt!!, values),
                    ) as Outcome.Ok
                ).value
            assertEquals("2026-12-16T17:05:00Z", saved.updatedAt)
            val putRequest = harness.takeRequest()
            assertEquals("PUT", putRequest.method)
            assertEquals("/admin/api/me/preferences", putRequest.url.encodedPath)
            val body = requestBody(putRequest)
            assertEquals(setOf("updated_at", "values"), body.keys)
            assertEquals(JsonPrimitive("2026-12-16T17:00:00Z"), body["updated_at"])
            val sentValues = body["values"]!!.jsonObject
            assertEquals(setOf("language", "units"), sentValues.keys)
            assertEquals(JsonPrimitive("en"), sentValues["language"])
            assertEquals(JsonNull, sentValues["units"])
        }

    @Test
    fun assistantAndChannelsUseMeRoutes() =
        runBlocking {
            harness.enqueueFixture("assistant.json")
            val assistant = (repository.loadAssistant() as Outcome.Ok).value
            assertEquals("biflok", assistant.choice)
            assertEquals(listOf("biflok", "pip"), assistant.options.map { it.id })
            assertEquals(listOf("Biflok", "Pip"), assistant.options.map { it.name })
            val getAssistant = harness.takeRequest()
            assertEquals("GET", getAssistant.method)
            assertEquals("/admin/api/me/assistant", getAssistant.url.encodedPath)

            harness.enqueueFixture("assistant_update.json")
            val updated = (repository.saveAssistantChoice("  pip  ") as Outcome.Ok).value
            assertEquals("pip", updated.choice)
            val putAssistant = harness.takeRequest()
            assertEquals("PUT", putAssistant.method)
            assertEquals("/admin/api/me/assistant", putAssistant.url.encodedPath)
            val body = requestBody(putAssistant)
            assertEquals(setOf("choice"), body.keys)
            assertEquals(JsonPrimitive("pip"), body["choice"])

            harness.enqueueFixture("channels.json")
            val channels = (repository.loadChannels() as Outcome.Ok).value
            assertEquals(true, channels.notifyEnabled)
            assertEquals(2, channels.channels.size)
            val matrix = channels.channels.first()
            assertEquals("matrix", matrix.kind)
            assertEquals("@hugo:matrix.example", matrix.target)
            assertEquals("direct", matrix.mode)
            assertTrue(matrix.enabled)
            assertFalse(channels.channels[1].enabled)
            val getChannels = harness.takeRequest()
            assertEquals("GET", getChannels.method)
            assertEquals("/admin/api/me/channels", getChannels.url.encodedPath)
        }

    @Test
    fun desktopAdminGetAndPutPreserveOtherFieldsWithoutMetadata() =
        runBlocking {
            harness.enqueueFixture("desktop_settings.json")
            val current = (repository.loadDesktopSettings(isAdmin = true) as Outcome.Ok).value
            assertTrue(current.supportsRemoteSwitch)
            assertEquals(true, current.remoteEnabled)
            assertEquals(25, current.maxSteps)
            assertEquals(true, current.dto.enabled)
            assertEquals(listOf("desktop.type_submit"), current.dto.confirmTools)
            val getRequest = harness.takeRequest()
            assertEquals("GET", getRequest.method)
            assertEquals("/admin/api/settings/desktop", getRequest.url.encodedPath)

            harness.enqueueFixture("desktop_settings_updated.json")
            val saved =
                (
                    repository.saveDesktopSettings(
                        current = current,
                        remoteEnabled = false,
                        maxSteps = 30,
                        isAdmin = true,
                    ) as Outcome.Ok
                ).value
            assertFalse(saved.remoteEnabled!!)
            assertEquals(30, saved.maxSteps)
            val putRequest = harness.takeRequest()
            assertEquals("PUT", putRequest.method)
            assertEquals("/admin/api/settings/desktop", putRequest.url.encodedPath)
            val body = requestBody(putRequest)
            assertEquals(JsonPrimitive(false), body["remote_enabled"])
            assertEquals(JsonPrimitive(30), body["max_steps"])
            assertEquals(JsonPrimitive(true), body["enabled"])
            assertEquals(JsonPrimitive(20), body["observe_min_seconds"])
            assertEquals(JsonPrimitive(false), body["retain_turn_text"])
            assertTrue(body.containsKey("confirm_tools"))
            assertTrue(body.containsKey("allowed_server_tools"))
            assertFalse(body.containsKey("updated_at"))
            assertFalse(body.containsKey("updated_by"))
        }

    @Test
    fun oldDesktopServerWithoutRemoteEnabledIsReadOnlyForKillSwitch() =
        runBlocking {
            harness.enqueueFixture("desktop_settings_old.json")
            val current = (repository.loadDesktopSettings(isAdmin = true) as Outcome.Ok).value
            assertFalse(current.supportsRemoteSwitch)
            assertNull(current.remoteEnabled)
            harness.takeRequest()

            val refused =
                repository.saveDesktopSettings(
                    current = current,
                    remoteEnabled = false,
                    maxSteps = 25,
                    isAdmin = true,
                )
            assertTrue(refused is Outcome.Err && refused.error is ApiError.Validation)
            assertNull(harness.server.takeRequest(100, TimeUnit.MILLISECONDS))

            harness.enqueueFixture("desktop_settings_old.json")
            val saved =
                (
                    repository.saveDesktopSettings(
                        current = current,
                        remoteEnabled = null,
                        maxSteps = 30,
                        isAdmin = true,
                    ) as Outcome.Ok
                ).value
            assertEquals(25, saved.maxSteps)
            val putRequest = harness.takeRequest()
            val body = requestBody(putRequest)
            assertFalse(body.containsKey("remote_enabled"))
            assertFalse(body.containsKey("updated_at"))
            assertEquals(JsonPrimitive(30), body["max_steps"])
        }

    @Test
    fun nonAdminNeverSendsAdminRequests() =
        runBlocking {
            val loadDesktop = repository.loadDesktopSettings(isAdmin = false)
            assertTrue(loadDesktop is Outcome.Err && loadDesktop.error is ApiError.Forbidden)

            val current =
                DesktopSettings(
                    raw = JsonObject(mapOf("remote_enabled" to JsonPrimitive(true))),
                    dto = DesktopSettingsDto(remoteEnabled = true),
                )
            val saveDesktop =
                repository.saveDesktopSettings(
                    current = current,
                    remoteEnabled = false,
                    maxSteps = 30,
                    isAdmin = false,
                )
            assertTrue(saveDesktop is Outcome.Err && saveDesktop.error is ApiError.Forbidden)

            val about = repository.loadAbout(isAdmin = false)
            assertTrue(about is Outcome.Err && about.error is ApiError.Forbidden)
            assertNull(harness.server.takeRequest(100, TimeUnit.MILLISECONDS))
        }

    @Test
    fun aboutAndSessionParseAdminShapes() =
        runBlocking {
            harness.enqueueFixture("session.json")
            val session = (repository.loadSession() as Outcome.Ok).value
            assertEquals("hugo", session.username)
            assertEquals("admin", session.role)
            val sessionRequest = harness.takeRequest()
            assertEquals("GET", sessionRequest.method)
            assertEquals("/admin/api/session", sessionRequest.url.encodedPath)

            harness.enqueueFixture("about.json")
            val about = (repository.loadAbout(isAdmin = true) as Outcome.Ok).value
            assertEquals("2026.12.16", about.release)
            assertEquals("Europe/Copenhagen", about.timezone)
            assertTrue(about.conversationRouting!!)
            assertEquals(14, about.traceRetentionDays)
            assertEquals(listOf("home"), about.mcpServers)
            val aboutRequest = harness.takeRequest()
            assertEquals("GET", aboutRequest.method)
            assertEquals("/admin/api/settings/about", aboutRequest.url.encodedPath)
        }

    @Test
    fun httpErrorsMapToApiErrors() =
        runBlocking {
            val profile = ProfileUpdateRequest("Hugo", "adult", null, null, "UTC", null, true, "at")
            harness.enqueueFixture("error_403.json", code = 403)
            assertEquals(
                Outcome.Err(ApiError.Forbidden("Ask an administrator to change these parts of your profile.")),
                repository.saveProfile(profile),
            )
            harness.enqueueFixture("error_404.json", code = 404)
            assertEquals(Outcome.Err(ApiError.NotFound), repository.saveProfile(profile))
            harness.enqueueFixture("error_409.json", code = 409)
            val conflict = repository.saveProfile(profile) as Outcome.Err
            assertEquals("Reload this profile before saving", (conflict.error as ApiError.Conflict).message)

            harness.enqueueFixture("error_422.json", code = 422)
            assertEquals(
                Outcome.Err(ApiError.Validation("Choose a valid timezone")),
                repository.saveProfile(profile),
            )
            harness.enqueueFixture("error_500.json", code = 500)
            assertEquals(
                Outcome.Err(ApiError.Server("The server had a problem.", "trace-test-1")),
                repository.saveProfile(profile),
            )
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()
            Unit
        }

    @Test
    fun offlineMapsToOfflineError() =
        runBlocking {
            val offline = SettingsTestHarness()
            offline.server.close()
            try {
                assertEquals(Outcome.Err(ApiError.Offline), offline.repository().loadProfile())
            } finally {
                offline.close()
            }
        }

    @Test
    fun desktopPutBodyRejectsMissingRemoteFieldAndDropsMetadata() {
        val raw =
            JsonObject(
                mapOf(
                    "enabled" to JsonPrimitive(true),
                    "remote_enabled" to JsonPrimitive(true),
                    "max_steps" to JsonPrimitive(20),
                    "updated_at" to JsonPrimitive("time"),
                    "updated_by" to JsonPrimitive("hugo"),
                    "custom_future" to JsonPrimitive("keep"),
                ),
            )
        val current = DesktopSettings(raw, DesktopSettingsDto(remoteEnabled = true, maxSteps = 20))
        val body = SettingsRepository.desktopPutBody(current, remoteEnabled = false, maxSteps = 30)!!
        assertEquals(JsonPrimitive(false), body["remote_enabled"])
        assertEquals(JsonPrimitive(30), body["max_steps"])
        assertEquals(JsonPrimitive("keep"), body["custom_future"])
        assertFalse(body.containsKey("updated_at"))
        assertFalse(body.containsKey("updated_by"))
        assertNull(
            SettingsRepository.desktopPutBody(
                current.copy(raw = JsonObject(mapOf("max_steps" to JsonPrimitive(20)))),
                remoteEnabled = false,
                maxSteps = 30,
            ),
        )
    }
}
