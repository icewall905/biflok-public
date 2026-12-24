package org.biflok.android.core.net

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import org.biflok.android.core.json.BiflokJson

sealed interface ApiError {
    data object Unauthorized : ApiError

    data class Forbidden(
        val message: String,
    ) : ApiError

    data object NotFound : ApiError

    data class Conflict(
        val message: String,
        val detail: JsonElement?,
    ) : ApiError

    data class Validation(
        val message: String,
    ) : ApiError

    data class Server(
        val message: String,
        val traceId: String? = null,
    ) : ApiError

    data object Offline : ApiError

    companion object {
        const val FALLBACK_MESSAGE = "Biflok is unavailable."
        const val UNREACHABLE_MESSAGE = "Biflok could not be reached. Check the connection and try again."

        fun fromHttp(
            status: Int,
            body: String?,
        ): ApiError {
            val data = parseObject(body)
            val detail = data?.get("detail")
            val message = messageFor(detail)
            val traceId = traceIdFor(detail)
            return when (status) {
                401 -> Unauthorized
                403 -> Forbidden(message)
                404 -> NotFound
                409 -> Conflict(message, detail)
                422 -> Validation(message)
                in 500..599 -> Server(message, traceId)
                else -> Server(message, traceId)
            }
        }

        private fun parseObject(body: String?): JsonObject? {
            if (body.isNullOrBlank()) return null
            return runCatching { BiflokJson.parseToJsonElement(body) }.getOrNull() as? JsonObject
        }

        // Mirrors web/src/lib/api.ts:
        // typeof detail === "string" ? detail : invalid?.msg ?? detail?.message ?? "Biflok is unavailable."
        private fun messageFor(detail: JsonElement?): String {
            if (detail is JsonPrimitive && detail.isString) return detail.content
            if (detail is JsonArray) {
                val first = detail.firstOrNull() as? JsonObject
                val msg = first?.get("msg")?.asStringOrNull()
                if (msg != null) return msg
                return FALLBACK_MESSAGE
            }
            if (detail is JsonObject) {
                val message = detail["message"]?.asStringOrNull()
                if (message != null) return message
            }
            return FALLBACK_MESSAGE
        }

        private fun traceIdFor(detail: JsonElement?): String? {
            if (detail !is JsonObject) return null
            val traceId = detail["trace_id"] ?: return null
            return when (traceId) {
                is JsonPrimitive -> traceId.contentOrNull
                else -> null
            }
        }

        private fun JsonElement.asStringOrNull(): String? = (this as? JsonPrimitive)?.takeIf { it.isString }?.content
    }
}

sealed interface Outcome<out T> {
    data class Ok<T>(
        val value: T,
    ) : Outcome<T>

    data class Err(
        val error: ApiError,
    ) : Outcome<Nothing>
}

val ApiError.displayMessage: String
    get() =
        when (this) {
            ApiError.Unauthorized -> "Sign in to continue."
            is ApiError.Forbidden -> message
            ApiError.NotFound -> "Not found."
            is ApiError.Conflict -> message
            is ApiError.Validation -> message
            is ApiError.Server -> message.ifBlank { ApiError.FALLBACK_MESSAGE }
            ApiError.Offline -> ApiError.UNREACHABLE_MESSAGE
        }
