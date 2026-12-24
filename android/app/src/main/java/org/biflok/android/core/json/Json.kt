package org.biflok.android.core.json

import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerializationException
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.PrimitiveSerialDescriptor
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.Json
import kotlinx.serialization.modules.SerializersModule
import kotlinx.serialization.modules.contextual
import java.time.Instant
import java.time.OffsetDateTime
import java.time.format.DateTimeParseException

object InstantSerializer : KSerializer<Instant> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("org.biflok.android.Instant", PrimitiveKind.STRING)

    override fun serialize(
        encoder: Encoder,
        value: Instant,
    ) {
        encoder.encodeString(value.toString())
    }

    override fun deserialize(decoder: Decoder): Instant {
        val raw = decoder.decodeString()
        return try {
            Instant.parse(raw)
        } catch (error: DateTimeParseException) {
            throw SerializationException("Invalid ISO-8601 instant: $raw", error)
        }
    }
}

object OffsetDateTimeSerializer : KSerializer<OffsetDateTime> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("org.biflok.android.OffsetDateTime", PrimitiveKind.STRING)

    override fun serialize(
        encoder: Encoder,
        value: OffsetDateTime,
    ) {
        encoder.encodeString(value.toString())
    }

    override fun deserialize(decoder: Decoder): OffsetDateTime {
        val raw = decoder.decodeString()
        return try {
            OffsetDateTime.parse(raw)
        } catch (error: DateTimeParseException) {
            throw SerializationException("Invalid ISO-8601 offset date-time: $raw", error)
        }
    }
}

val BiflokSerializersModule: SerializersModule =
    SerializersModule {
        contextual(Instant::class, InstantSerializer)
        contextual(OffsetDateTime::class, OffsetDateTimeSerializer)
    }

val BiflokJson: Json =
    Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        coerceInputValues = true
        serializersModule = BiflokSerializersModule
    }
