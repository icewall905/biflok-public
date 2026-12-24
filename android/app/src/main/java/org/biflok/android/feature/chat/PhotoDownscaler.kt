package org.biflok.android.feature.chat

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ImageDecoder
import android.net.Uri
import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import kotlin.math.max
import kotlin.math.roundToInt

data class DownscaledPhoto(
    val dataUrl: String,
    val width: Int,
    val height: Int,
    val byteSize: Int,
)

/** Turns a picked picture into a JPEG data URL no larger than 1600 px or 5 MB. */
object PhotoDownscaler {
    const val MAX_DIMENSION = 1600
    const val MAX_BYTES = 5 * 1024 * 1024
    const val JPEG_QUALITY = 85

    fun fitWithin(
        width: Int,
        height: Int,
        maxDimension: Int = MAX_DIMENSION,
    ): Pair<Int, Int> {
        require(width > 0 && height > 0) { "A picture must have a size." }
        require(maxDimension > 0) { "The maximum dimension must be positive." }
        val longest = max(width, height)
        if (longest <= maxDimension) return width to height
        val scale = maxDimension.toDouble() / longest.toDouble()
        val targetWidth = max(1, (width * scale).roundToInt())
        val targetHeight = max(1, (height * scale).roundToInt())
        return targetWidth to targetHeight
    }

    suspend fun load(
        context: Context,
        uri: Uri,
        maxDimension: Int = MAX_DIMENSION,
        maxBytes: Int = MAX_BYTES,
    ): Result<DownscaledPhoto> =
        withContext(Dispatchers.IO) {
            runCatching {
                val source = ImageDecoder.createSource(context.contentResolver, uri)
                val bitmap =
                    ImageDecoder.decodeBitmap(source) { decoder, info, _ ->
                        val (targetWidth, targetHeight) =
                            fitWithin(info.size.width, info.size.height, maxDimension)
                        decoder.setTargetSize(targetWidth, targetHeight)
                        decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                    }
                try {
                    downscaleBitmap(bitmap, maxDimension, maxBytes)
                } finally {
                    bitmap.recycle()
                }
            }
        }

    suspend fun downscale(
        bitmap: Bitmap,
        maxDimension: Int = MAX_DIMENSION,
        maxBytes: Int = MAX_BYTES,
    ): Result<DownscaledPhoto> =
        withContext(Dispatchers.Default) {
            runCatching { downscaleBitmap(bitmap, maxDimension, maxBytes) }
        }

    internal fun downscaleBitmap(
        source: Bitmap,
        maxDimension: Int = MAX_DIMENSION,
        maxBytes: Int = MAX_BYTES,
    ): DownscaledPhoto {
        val (targetWidth, targetHeight) = fitWithin(source.width, source.height, maxDimension)
        var scale = 1.0
        while (true) {
            val width = max(1, (targetWidth * scale).roundToInt())
            val height = max(1, (targetHeight * scale).roundToInt())
            val flattened = flattenToWhiteJpegSource(source, width, height)
            try {
                for (quality in QUALITY_STEPS) {
                    val bytes = compressJpeg(flattened, quality)
                    if (bytes.size <= maxBytes) {
                        val dataUrl =
                            "data:image/jpeg;base64," +
                                Base64.encodeToString(bytes, Base64.NO_WRAP)
                        return DownscaledPhoto(
                            dataUrl = dataUrl,
                            width = width,
                            height = height,
                            byteSize = bytes.size,
                        )
                    }
                }
            } finally {
                if (flattened !== source) flattened.recycle()
            }
            if (width == 1 && height == 1) {
                error("That picture could not be made small enough to send.")
            }
            scale *= 0.75
        }
    }

    private fun flattenToWhiteJpegSource(
        source: Bitmap,
        width: Int,
        height: Int,
    ): Bitmap {
        val scaled =
            if (source.width == width && source.height == height) {
                source
            } else {
                Bitmap.createScaledBitmap(source, width, height, true)
            }
        val flattened = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(flattened)
        canvas.drawColor(Color.WHITE)
        canvas.drawBitmap(scaled, 0f, 0f, null)
        if (scaled !== source) scaled.recycle()
        return flattened
    }

    private fun compressJpeg(
        bitmap: Bitmap,
        quality: Int,
    ): ByteArray {
        val out = ByteArrayOutputStream()
        check(bitmap.compress(Bitmap.CompressFormat.JPEG, quality, out)) {
            "That picture could not be encoded."
        }
        return out.toByteArray()
    }

    private val QUALITY_STEPS = intArrayOf(JPEG_QUALITY, 70, 55, 40, 25)

    fun decodeJpegDimensions(bytes: ByteArray): Pair<Int, Int>? {
        val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options)
        if (options.outWidth <= 0 || options.outHeight <= 0) return null
        return options.outWidth to options.outHeight
    }
}
