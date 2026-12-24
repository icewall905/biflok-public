package org.biflok.android.feature.settings

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

// DTOs follow the server shapes:
// - server/biflok/people_api.py Profile / UpdateProfile / Channels / PreferenceValues
// - server/biflok/me_api.py /profile, /preferences, /assistant, /channels
// - server/biflok/desktop/settings.py DesktopSettings
// - server/biflok/admin.py /session and /settings/about
// Optional fields are nullable with defaults so old and new server shapes both parse.

@Serializable
data class ProfileDto(
    val key: String? = null,
    @SerialName("display_name") val displayName: String = "",
    val kind: String = "guest",
    val birthday: String? = null,
    val language: String? = null,
    val timezone: String = "UTC",
    val gender: String? = null,
    val enabled: Boolean = true,
    @SerialName("updated_at") val updatedAt: String? = null,
)

@Serializable
data class ProfileUpdateRequest(
    @SerialName("display_name") val displayName: String,
    val kind: String,
    val birthday: String? = null,
    val language: String? = null,
    val timezone: String,
    val gender: String? = null,
    val enabled: Boolean,
    @SerialName("updated_at") val updatedAt: String,
)

@Serializable
data class PreferenceRowDto(
    val key: String = "",
    val value: JsonElement? = null,
    val source: String? = null,
    val confidence: JsonElement? = null,
    @SerialName("source_turn_id") val sourceTurnId: JsonElement? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
) {
    fun stringValue(): String? = (value as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull
}

@Serializable
data class PreferencesDto(
    @SerialName("updated_at") val updatedAt: String? = null,
    val preferences: List<PreferenceRowDto> = emptyList(),
) {
    fun valueOf(key: String): String? = preferences.firstOrNull { it.key == key }?.stringValue()
}

@Serializable
data class PreferencesUpdateRequest(
    @SerialName("updated_at") val updatedAt: String,
    val values: JsonObject,
)

@Serializable
data class PreferencesUpdateResponse(
    @SerialName("updated_at") val updatedAt: String? = null,
)

@Serializable
data class AssistantOptionDto(
    val id: String = "",
    val name: String = "",
)

@Serializable
data class AssistantDto(
    val choice: String = "",
    val options: List<AssistantOptionDto> = emptyList(),
)

@Serializable
data class AssistantChoiceRequest(
    val choice: String,
)

@Serializable
data class AssistantChoiceResponse(
    val choice: String = "",
)

@Serializable
data class ChannelDto(
    val kind: String = "",
    val target: String = "",
    val priority: Int = 100,
    @SerialName("quiet_hours") val quietHours: JsonElement? = null,
    val enabled: Boolean = true,
    @SerialName("presence_entity") val presenceEntity: String? = null,
    val mode: String? = null,
)

@Serializable
data class ChannelsDto(
    @SerialName("updated_at") val updatedAt: String? = null,
    val channels: List<ChannelDto> = emptyList(),
    @SerialName("notify_enabled") val notifyEnabled: Boolean? = null,
)

@Serializable
data class DesktopSettingsDto(
    val enabled: Boolean = true,
    @SerialName("remote_enabled") val remoteEnabled: Boolean? = null,
    @SerialName("max_steps") val maxSteps: Int = 25,
    @SerialName("observe_min_seconds") val observeMinSeconds: Int = 20,
    @SerialName("confirm_tools") val confirmTools: List<String> = emptyList(),
    @SerialName("allowed_server_tools") val allowedServerTools: List<String> = emptyList(),
    @SerialName("retain_turn_text") val retainTurnText: Boolean = false,
    @SerialName("updated_at") val updatedAt: String? = null,
    @SerialName("updated_by") val updatedBy: String? = null,
)

/**
 * The parsed Desktop settings plus the raw object returned by the server.
 *
 * Keeping the raw object lets the app PUT back every server field it does not edit
 * (the PUT model forbids extra keys and fills defaults for omitted ones).
 */
data class DesktopSettings(
    val raw: JsonObject,
    val dto: DesktopSettingsDto,
) {
    val supportsRemoteSwitch: Boolean get() = raw.containsKey(KEY_REMOTE_ENABLED)

    val remoteEnabled: Boolean? get() = dto.remoteEnabled

    val maxSteps: Int get() = dto.maxSteps

    companion object {
        const val KEY_REMOTE_ENABLED = "remote_enabled"
        const val KEY_MAX_STEPS = "max_steps"
        const val MIN_STEPS = 1
        const val MAX_STEPS = 60
    }
}

@Serializable
data class SessionInfoDto(
    val username: String = "",
    val role: String = "",
)

@Serializable
data class AboutDto(
    val release: String? = null,
    val timezone: String? = null,
    @SerialName("fast_path_mode") val fastPathMode: String? = null,
    @SerialName("conversation_routing") val conversationRouting: Boolean? = null,
    @SerialName("routing_shadow") val routingShadow: Boolean? = null,
    @SerialName("tool_rounds") val toolRounds: Int? = null,
    @SerialName("trace_retention_days") val traceRetentionDays: Int? = null,
    @SerialName("trace_retain_messages") val traceRetainMessages: Boolean? = null,
    @SerialName("secure_cookie") val secureCookie: Boolean? = null,
    @SerialName("has_agent_token") val hasAgentToken: Boolean? = null,
    @SerialName("has_curator_url") val hasCuratorUrl: Boolean? = null,
    @SerialName("has_secret_key") val hasSecretKey: Boolean? = null,
    @SerialName("mcp_servers") val mcpServers: List<String> = emptyList(),
)
