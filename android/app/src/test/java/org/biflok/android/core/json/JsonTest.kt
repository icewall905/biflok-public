package org.biflok.android.core.json

import kotlinx.serialization.Contextual
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant
import java.time.OffsetDateTime

class JsonTest {
    @Serializable
    private data class Timed(
        @Contextual val at: Instant,
        @Contextual val offset: OffsetDateTime,
        val optional: String? = null,
        val count: Int = 5,
    )

    @Serializable
    private data class WithDefault(
        val count: Int = 5,
    )

    @Serializable
    private enum class Status { ACTIVE, PAUSED }

    @Serializable
    private data class Coerced(
        val status: Status = Status.PAUSED,
        val count: Int = 5,
    )

    @Test
    fun ignoresUnknownKeysAndOmitsExplicitNulls() {
        val parsed =
            BiflokJson.decodeFromString(
                Timed.serializer(),
                """
                {
                  "at": "2026-12-16T14:00:00Z",
                  "offset": "2026-12-16T15:00:00+01:00",
                  "unknown": {"nested": true}
                }
                """.trimIndent(),
            )

        assertEquals(Instant.parse("2026-12-16T14:00:00Z"), parsed.at)
        assertEquals(OffsetDateTime.parse("2026-12-16T15:00:00+01:00"), parsed.offset)
        assertEquals(5, parsed.count)

        val encoded = BiflokJson.encodeToString(parsed)
        assertFalse(encoded.contains("optional"))
        assertFalse(encoded.contains("null"))
        assertTrue(encoded.contains("2026-12-16T14:00:00Z"))
    }

    @Test
    fun coerceInputValuesUsesDefaults() {
        val parsed = BiflokJson.decodeFromString(Coerced.serializer(), """{"status":"BOGUS","count":null}""")
        assertEquals(Status.PAUSED, parsed.status)
        assertEquals(5, parsed.count)
    }

    @Test
    fun serializesDefaultValuesByDefaultAsStandardJson() {
        val parsed = BiflokJson.decodeFromString(WithDefault.serializer(), "{}")
        assertEquals(5, parsed.count)
    }
}
