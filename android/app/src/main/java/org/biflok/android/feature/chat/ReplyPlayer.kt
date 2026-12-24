package org.biflok.android.feature.chat

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaDataSource
import android.media.MediaPlayer
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlin.coroutines.resume

interface ReplyPlayer {
    /** Plays [audio] to its end; cancelling stops it. A clip that cannot be played ends at once. */
    suspend fun play(audio: ByteArray)
}

/** Plays a spoken reply from memory, lowering other sound meanwhile. */
class AndroidReplyPlayer(
    context: Context,
) : ReplyPlayer {
    private val audioManager = context.getSystemService(AudioManager::class.java)

    override suspend fun play(audio: ByteArray) {
        val attributes =
            AudioAttributes
                .Builder()
                .setUsage(AudioAttributes.USAGE_ASSISTANT)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build()
        val focus =
            AudioFocusRequest
                .Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                .setAudioAttributes(attributes)
                .build()
        val player = MediaPlayer()
        audioManager.requestAudioFocus(focus)
        try {
            suspendCancellableCoroutine { continuation ->
                fun finish() {
                    if (continuation.isActive) continuation.resume(Unit)
                }
                player.setOnPreparedListener { it.start() }
                player.setOnCompletionListener { finish() }
                player.setOnErrorListener { _, _, _ ->
                    finish()
                    true
                }
                try {
                    player.setAudioAttributes(attributes)
                    player.setDataSource(BytesSource(audio))
                    player.prepareAsync()
                } catch (_: Exception) {
                    finish()
                }
            }
        } finally {
            player.release()
            audioManager.abandonAudioFocusRequest(focus)
        }
    }
}

private class BytesSource(
    private val bytes: ByteArray,
) : MediaDataSource() {
    override fun readAt(
        position: Long,
        buffer: ByteArray,
        offset: Int,
        size: Int,
    ): Int {
        if (position >= bytes.size) return -1
        val count = minOf(size, bytes.size - position.toInt())
        bytes.copyInto(buffer, offset, position.toInt(), position.toInt() + count)
        return count
    }

    override fun getSize(): Long = bytes.size.toLong()

    override fun close() = Unit
}
