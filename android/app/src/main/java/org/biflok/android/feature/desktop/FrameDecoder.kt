package org.biflok.android.feature.desktop

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import java.util.Base64

/**
 * Turns a `frame.data` URL into a bitmap entirely in memory. Frames are never written to disk
 * or handed to an image loader with a disk cache (06 §6.2); the screen keeps only the latest one.
 */
object FrameDecoder {
    private const val MAX_FRAME_BYTES = 8 * 1024 * 1024

    fun decodeBytes(dataUrl: String): ByteArray? {
        if (!dataUrl.startsWith("data:image/", ignoreCase = true)) return null
        val comma = dataUrl.indexOf(',')
        if (comma < 0) return null
        if (!dataUrl.substring(0, comma).endsWith(";base64", ignoreCase = true)) return null
        val payload = dataUrl.substring(comma + 1)
        if (payload.isEmpty() || payload.length > MAX_FRAME_BYTES / 3 * 4 + 4) return null
        return try {
            Base64.getDecoder().decode(payload)
        } catch (_: IllegalArgumentException) {
            null
        }
    }

    /** Call off the main thread. */
    fun decode(dataUrl: String): Bitmap? {
        val bytes = decodeBytes(dataUrl) ?: return null
        return try {
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
        } catch (_: OutOfMemoryError) {
            null
        } catch (_: RuntimeException) {
            null
        }
    }
}
