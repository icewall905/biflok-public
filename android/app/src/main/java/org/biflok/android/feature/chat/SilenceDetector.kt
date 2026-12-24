package org.biflok.android.feature.chat

import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/**
 * Tells when a person has finished talking, from the loudness of 16-bit little-endian mono PCM.
 *
 * Speech is whatever stands well above the quietest sound so far. That floor starts at the first
 * sound, before most people have begun, so a steady hum is not speech, and it creeps up slowly.
 */
internal class SilenceDetector {
    private var floor = 0.0
    private var speechMillis = 0L
    private var quietMillis = 0L

    /** Whether anything long enough to be a word was heard. */
    val heardSpeech: Boolean get() = speechMillis >= MIN_SPEECH_MILLIS

    /** Takes the next [length] bytes; true once the person is done, or never began. */
    fun isOver(
        pcm: ByteArray,
        length: Int,
    ): Boolean {
        val samples = length / 2
        if (samples == 0) return false
        val millis = samples * 1000L / WavEncoder.SAMPLE_RATE
        val loudness = loudness(pcm, samples)
        if (floor == 0.0) floor = loudness.coerceIn(1.0, MAX_START_FLOOR)
        val speaking = loudness > max(MIN_SPEECH, floor * SPEECH_RATIO)
        floor = min(loudness, floor * FLOOR_RISE).coerceAtLeast(1.0)
        if (speaking) {
            speechMillis += millis
            quietMillis = 0
        } else {
            quietMillis += millis
        }
        return quietMillis >= if (heardSpeech) END_SILENCE_MILLIS else NO_SPEECH_MILLIS
    }

    private fun loudness(
        pcm: ByteArray,
        samples: Int,
    ): Double {
        var sum = 0.0
        for (index in 0 until samples) {
            val sample = (pcm[index * 2 + 1].toInt() shl 8) or (pcm[index * 2].toInt() and 0xFF)
            sum += sample.toDouble() * sample
        }
        return sqrt(sum / samples)
    }

    companion object {
        const val END_SILENCE_MILLIS = 1_200L
        const val NO_SPEECH_MILLIS = 6_000L
        const val MIN_SPEECH_MILLIS = 200L

        /** Someone already talking at the start must not pass for the room's own noise. */
        private const val MAX_START_FLOOR = 600.0
        private const val MIN_SPEECH = 300.0
        private const val SPEECH_RATIO = 2.5
        private const val FLOOR_RISE = 1.03
    }
}
