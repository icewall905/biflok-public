package org.biflok.android.feature.chat

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class WavEncoderTest {
    @Test
    fun encodes16kHzMonoPcmWavHeader() {
        val pcm = ByteArray(320) { index -> (index % 127).toByte() }
        val wav = WavEncoder.encode(pcm)

        assertEquals(WavEncoder.WAV_HEADER_BYTES + pcm.size, wav.size)
        assertArrayEquals("RIFF".toByteArray(Charsets.US_ASCII), wav.copyOfRange(0, 4))
        assertArrayEquals("WAVE".toByteArray(Charsets.US_ASCII), wav.copyOfRange(8, 12))
        assertArrayEquals("fmt ".toByteArray(Charsets.US_ASCII), wav.copyOfRange(12, 16))
        assertArrayEquals("data".toByteArray(Charsets.US_ASCII), wav.copyOfRange(36, 40))
        assertArrayEquals(pcm, wav.copyOfRange(44, wav.size))

        val buffer = ByteBuffer.wrap(wav).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals(36 + pcm.size, buffer.getInt(4))
        assertEquals(16, buffer.getInt(16))
        assertEquals(1, buffer.getShort(20).toInt())
        assertEquals(1, buffer.getShort(22).toInt())
        assertEquals(16_000, buffer.getInt(24))
        assertEquals(32_000, buffer.getInt(28))
        assertEquals(2, buffer.getShort(32).toInt())
        assertEquals(16, buffer.getShort(34).toInt())
        assertEquals(pcm.size, buffer.getInt(40))
    }
}
