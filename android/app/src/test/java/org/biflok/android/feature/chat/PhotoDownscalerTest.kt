package org.biflok.android.feature.chat

import android.graphics.Bitmap
import android.graphics.Color
import android.util.Base64
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.Random

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PhotoDownscalerTest {
    @Test
    fun fitWithinKeepsAspectRatioAndCapsLongestSide() {
        assertEquals(1600 to 1200, PhotoDownscaler.fitWithin(3200, 2400))
        assertEquals(400 to 1600, PhotoDownscaler.fitWithin(1000, 4000))
        assertEquals(800 to 600, PhotoDownscaler.fitWithin(800, 600))
        assertEquals(1 to 1600, PhotoDownscaler.fitWithin(1, 5000))
    }

    @Test
    fun downscalesLargePictureToAtMost1600PxAnd5MbJpegDataUrl() =
        runBlocking {
            val source = Bitmap.createBitmap(3200, 2400, Bitmap.Config.ARGB_8888)
            source.eraseColor(Color.rgb(240, 180, 60))
            try {
                val result = PhotoDownscaler.downscale(source).getOrThrow()

                assertTrue(result.width <= 1600)
                assertTrue(result.height <= 1600)
                assertEquals(1600, result.width)
                assertEquals(1200, result.height)
                assertTrue(result.dataUrl.startsWith("data:image/jpeg;base64,"))
                val bytes = decodeDataUrlBytes(result.dataUrl)
                assertEquals(result.byteSize, bytes.size)
                assertTrue(bytes.size <= PhotoDownscaler.MAX_BYTES)
                val dimensions = PhotoDownscaler.decodeJpegDimensions(bytes)
                assertEquals(1600 to 1200, dimensions)
            } finally {
                source.recycle()
            }
        }

    @Test
    fun keepsShrinkingQualityAndDimensionsUntilUnderByteCap() =
        runBlocking {
            val source = Bitmap.createBitmap(800, 600, Bitmap.Config.ARGB_8888)
            val random = Random(42)
            val pixels = IntArray(800 * 600) { random.nextInt() or 0xFF000000.toInt() }
            source.setPixels(pixels, 0, 800, 0, 0, 800, 600)
            val cap = 30_000
            try {
                val result = PhotoDownscaler.downscale(source, maxBytes = cap).getOrThrow()

                assertTrue(result.width <= 800)
                assertTrue(result.height <= 600)
                assertTrue(result.byteSize <= cap)
                val bytes = decodeDataUrlBytes(result.dataUrl)
                assertEquals(result.byteSize, bytes.size)
                assertTrue(bytes.size <= cap)
                val dimensions = PhotoDownscaler.decodeJpegDimensions(bytes)
                assertNotNull(dimensions)
                assertEquals(result.width to result.height, dimensions)
            } finally {
                source.recycle()
            }
        }

    private fun decodeDataUrlBytes(dataUrl: String): ByteArray {
        val comma = dataUrl.indexOf(',')
        assertTrue(comma > 0)
        return Base64.decode(dataUrl.substring(comma + 1), Base64.DEFAULT)
    }
}
