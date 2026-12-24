package org.biflok.android.core.net

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ApiErrorTest {
    @Test
    fun maps401ToUnauthorized() {
        assertEquals(ApiError.Unauthorized, ApiError.fromHttp(401, """{"detail":"Sign in to continue"}"""))
    }

    @Test
    fun maps403WithStringDetail() {
        assertEquals(
            ApiError.Forbidden("Administrator access required"),
            ApiError.fromHttp(403, """{"detail":"Administrator access required"}"""),
        )
    }

    @Test
    fun maps403WithMissingBodyToFallbackMessage() {
        assertEquals(ApiError.Forbidden("Biflok is unavailable."), ApiError.fromHttp(403, null))
    }

    @Test
    fun maps404ToNotFound() {
        assertEquals(ApiError.NotFound, ApiError.fromHttp(404, """{"detail":"Job not found"}"""))
    }

    @Test
    fun maps409WithMessageAndDetail() {
        val error =
            ApiError.fromHttp(
                409,
                """{"detail":{"message":"Conflict happened","trace_id":42,"extra":"kept"}}""",
            ) as ApiError.Conflict
        assertEquals("Conflict happened", error.message)
        assertTrue(error.detail is JsonObject)
        assertEquals("kept", (error.detail as JsonObject)["extra"]?.let { (it as JsonPrimitive).content })
    }

    @Test
    fun maps422StringDetail() {
        assertEquals(
            ApiError.Validation("Check the required fields and their lengths."),
            ApiError.fromHttp(422, """{"detail":"Check the required fields and their lengths."}"""),
        )
    }

    @Test
    fun maps422ListDetailUsingFirstMsg() {
        val body =
            """
            {"detail":[{"loc":["body","name"],"msg":"Field required","type":"missing"}]}
            """.trimIndent()
        assertEquals(ApiError.Validation("Field required"), ApiError.fromHttp(422, body))
    }

    @Test
    fun mapsObjectDetailUsingMessage() {
        assertEquals(
            ApiError.Conflict("Object message", JsonObject(mapOf("message" to JsonPrimitive("Object message")))),
            ApiError.fromHttp(409, """{"detail":{"message":"Object message"}}"""),
        )
    }

    @Test
    fun mapsObjectDetailWithTraceIdOn5xx() {
        val error =
            ApiError.fromHttp(500, """{"detail":{"message":"Boom","trace_id":123}}""") as ApiError.Server
        assertEquals("Boom", error.message)
        assertEquals("123", error.traceId)
    }

    @Test
    fun mapsListDetailWithMessagePropertyMissingToFallback() {
        assertEquals(
            ApiError.Validation("Biflok is unavailable."),
            ApiError.fromHttp(422, """{"detail":[{"message":"not used by web"}]}"""),
        )
    }

    @Test
    fun maps503WithStringDetail() {
        assertEquals(
            ApiError.Server("Database unavailable", null),
            ApiError.fromHttp(503, """{"detail":"Database unavailable"}"""),
        )
    }

    @Test
    fun maps5xxWithNonJsonBodyToFallback() {
        assertEquals(ApiError.Server("Biflok is unavailable.", null), ApiError.fromHttp(502, "<html>bad</html>"))
    }

    @Test
    fun mapsArrayDetailNonObjectFirstElementToFallback() {
        assertEquals(
            ApiError.Validation("Biflok is unavailable."),
            ApiError.fromHttp(422, """{"detail":["plain"]}"""),
        )
    }
}
