package org.biflok.android.feature.settings

import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome

interface SettingsDataSource {
    suspend fun loadProfile(): Outcome<ProfileDto>

    suspend fun saveProfile(request: ProfileUpdateRequest): Outcome<ProfileDto>

    suspend fun loadPreferences(): Outcome<PreferencesDto>

    suspend fun savePreferences(request: PreferencesUpdateRequest): Outcome<PreferencesUpdateResponse>

    suspend fun loadAssistant(): Outcome<AssistantDto>

    suspend fun saveAssistantChoice(choice: String): Outcome<AssistantChoiceResponse>

    suspend fun loadChannels(): Outcome<ChannelsDto>

    suspend fun loadDesktopSettings(isAdmin: Boolean): Outcome<DesktopSettings>

    suspend fun saveDesktopSettings(
        current: DesktopSettings,
        remoteEnabled: Boolean?,
        maxSteps: Int,
        isAdmin: Boolean,
    ): Outcome<DesktopSettings>

    suspend fun loadSession(): Outcome<SessionInfoDto>

    suspend fun loadAbout(isAdmin: Boolean): Outcome<AboutDto>
}

/**
 * Reads and writes the signed-in person's settings and the admin-only desktop/about endpoints.
 * Admin endpoints never leave the device unless the caller is an administrator.
 */
class SettingsRepository(
    private val clientFor: suspend () -> ApiClient,
) : SettingsDataSource {
    override suspend fun loadProfile(): Outcome<ProfileDto> = withApi { it.getProfile() }

    override suspend fun saveProfile(request: ProfileUpdateRequest): Outcome<ProfileDto> = withApi { it.putProfile(request) }

    override suspend fun loadPreferences(): Outcome<PreferencesDto> = withApi { it.getPreferences() }

    override suspend fun savePreferences(request: PreferencesUpdateRequest): Outcome<PreferencesUpdateResponse> =
        withApi { it.putPreferences(request) }

    override suspend fun loadAssistant(): Outcome<AssistantDto> = withApi { it.getAssistant() }

    override suspend fun saveAssistantChoice(choice: String): Outcome<AssistantChoiceResponse> =
        withApi { it.putAssistant(AssistantChoiceRequest(choice.trim())) }

    override suspend fun loadChannels(): Outcome<ChannelsDto> = withApi { it.getChannels() }

    override suspend fun loadDesktopSettings(isAdmin: Boolean): Outcome<DesktopSettings> {
        if (!isAdmin) {
            return Outcome.Err(ApiError.Forbidden(ADMIN_ONLY_MESSAGE))
        }
        return withApi { api ->
            parseDesktop(api.getDesktopSettings())
        }
    }

    override suspend fun saveDesktopSettings(
        current: DesktopSettings,
        remoteEnabled: Boolean?,
        maxSteps: Int,
        isAdmin: Boolean,
    ): Outcome<DesktopSettings> {
        if (!isAdmin) {
            return Outcome.Err(ApiError.Forbidden(ADMIN_ONLY_MESSAGE))
        }
        val body =
            desktopPutBody(
                current = current,
                remoteEnabled = remoteEnabled,
                maxSteps = maxSteps,
            ) ?: return Outcome.Err(
                ApiError.Validation(
                    "This server does not expose the remote control kill switch yet.",
                ),
            )
        return withApi { api -> parseDesktop(api.putDesktopSettings(body)) }
    }

    override suspend fun loadSession(): Outcome<SessionInfoDto> = withApi { it.getSession() }

    override suspend fun loadAbout(isAdmin: Boolean): Outcome<AboutDto> {
        if (!isAdmin) {
            return Outcome.Err(ApiError.Forbidden(ADMIN_ONLY_MESSAGE))
        }
        return withApi { it.getAbout() }
    }

    private suspend fun <T> withApi(block: suspend (SettingsApi) -> T): Outcome<T> {
        val client =
            try {
                clientFor()
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                return Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
            }
        return client.outcome {
            block(client.create(SettingsApi::class.java))
        }
    }

    companion object {
        const val ADMIN_ONLY_MESSAGE = "Only administrators can change Desktop settings."

        private val SERVER_METADATA_KEYS = setOf("updated_at", "updated_by")

        fun parseDesktop(raw: JsonObject): DesktopSettings {
            val dto = BiflokJson.decodeFromJsonElement(DesktopSettingsDto.serializer(), raw)
            return DesktopSettings(raw = raw, dto = dto)
        }

        /**
         * Builds the PUT body from what the server returned, dropping only read-only metadata
         * and changing only [remoteEnabled] (when the server exposes it) and [maxSteps].
         * Returns null when [remoteEnabled] was requested but the server has no such field.
         */
        fun desktopPutBody(
            current: DesktopSettings,
            remoteEnabled: Boolean?,
            maxSteps: Int,
        ): JsonObject? {
            val supportsRemote = current.raw.containsKey(DesktopSettings.KEY_REMOTE_ENABLED)
            if (remoteEnabled != null && !supportsRemote) return null
            val merged =
                current.raw
                    .filterKeys { it !in SERVER_METADATA_KEYS }
                    .toMutableMap()
            if (supportsRemote && remoteEnabled != null) {
                merged[DesktopSettings.KEY_REMOTE_ENABLED] = JsonPrimitive(remoteEnabled)
            }
            merged[DesktopSettings.KEY_MAX_STEPS] = JsonPrimitive(maxSteps)
            return JsonObject(merged)
        }

        fun create(clientFor: suspend () -> ApiClient): SettingsRepository = SettingsRepository(clientFor)
    }
}
