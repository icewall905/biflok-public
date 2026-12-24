package org.biflok.android.feature.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SilenceDetectorTest {
    /** 100 ms of a square wave this loud. */
    private fun frame(loudness: Int): ByteArray =
        ByteArray(3200).also { pcm ->
            for (index in 0 until pcm.size / 2) {
                val sample = if (index % 2 == 0) loudness else -loudness
                pcm[index * 2] = sample.toByte()
                pcm[index * 2 + 1] = (sample shr 8).toByte()
            }
        }

    /** Feeds one frame per loudness; how many it took to end, or null. */
    private fun SilenceDetector.framesUntilOver(loudness: List<Int>): Int? =
        loudness.indexOfFirst { isOver(frame(it), 3200) }.takeIf { it >= 0 }?.plus(1)

    @Test
    fun endsAfterThePauseThatFollowsSpeech() {
        val detector = SilenceDetector()
        assertEquals(27, detector.framesUntilOver(List(5) { 40 } + List(10) { 2000 } + List(30) { 40 }))
        assertTrue(detector.heardSpeech)
    }

    @Test
    fun shortPausesBetweenWordsDoNotEndIt() {
        val sentence = List(6) { List(5) { 1500 } + List(8) { 60 } }.flatten()
        assertEquals(null, SilenceDetector().framesUntilOver(sentence))
    }

    @Test
    fun givesUpWhenNobodySpeaks() {
        val detector = SilenceDetector()
        assertEquals(60, detector.framesUntilOver(List(100) { 40 }))
        assertFalse(detector.heardSpeech)
    }

    @Test
    fun steadyHumIsNotSpeechButTalkingOverItIs() {
        assertFalse(SilenceDetector().also { it.framesUntilOver(List(100) { 500 }) }.heardSpeech)
        val detector = SilenceDetector()
        assertEquals(27, detector.framesUntilOver(List(5) { 500 } + List(10) { 3000 } + List(30) { 500 }))
        assertTrue(detector.heardSpeech)
    }

    @Test
    fun hearsSomeoneWhoIsAlreadyTalking() {
        val detector = SilenceDetector()
        assertEquals(22, detector.framesUntilOver(List(10) { 2000 } + List(30) { 40 }))
        assertTrue(detector.heardSpeech)
    }
}
