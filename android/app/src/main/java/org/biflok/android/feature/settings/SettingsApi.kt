package org.biflok.android.feature.settings

import kotlinx.serialization.json.JsonObject
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.PUT

/** Retrofit surface for Settings and About (paths relative to /admin/api/). */
interface SettingsApi {
    @GET("me/profile")
    suspend fun getProfile(): ProfileDto

    @PUT("me/profile")
    suspend fun putProfile(
        @Body body: ProfileUpdateRequest,
    ): ProfileDto

    @GET("me/preferences")
    suspend fun getPreferences(): PreferencesDto

    @PUT("me/preferences")
    suspend fun putPreferences(
        @Body body: PreferencesUpdateRequest,
    ): PreferencesUpdateResponse

    @GET("me/assistant")
    suspend fun getAssistant(): AssistantDto

    @PUT("me/assistant")
    suspend fun putAssistant(
        @Body body: AssistantChoiceRequest,
    ): AssistantChoiceResponse

    @GET("me/channels")
    suspend fun getChannels(): ChannelsDto

    @GET("settings/desktop")
    suspend fun getDesktopSettings(): JsonObject

    @PUT("settings/desktop")
    suspend fun putDesktopSettings(
        @Body body: JsonObject,
    ): JsonObject

    @GET("session")
    suspend fun getSession(): SessionInfoDto

    @GET("settings/about")
    suspend fun getAbout(): AboutDto
}
