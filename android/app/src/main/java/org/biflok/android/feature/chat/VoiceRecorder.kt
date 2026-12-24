package org.biflok.android.feature.chat

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.max

interface VoiceRecorder {
    /**
     * Starts recording. With [onOver] the recorder also listens for the end of the speech and
     * calls it once, from its own thread, when the person is done; its argument says whether they
     * said anything. The recording still waits for [stop] or [cancel].
     */
    fun start(onOver: ((heardSpeech: Boolean) -> Unit)? = null): Boolean

    /** Ends the recording; a returned file belongs to the caller, who must delete it. */
    suspend fun stop(): File?

    fun cancel()
}

/** Encodes 16-bit PCM as the 16 kHz mono WAV the speech endpoint accepts. */
object WavEncoder {
    const val SAMPLE_RATE = 16_000
    const val CHANNELS = 1
    const val BITS_PER_SAMPLE = 16

    fun encode(
        pcm: ByteArray,
        sampleRate: Int = SAMPLE_RATE,
        channels: Int = CHANNELS,
        bitsPerSample: Int = BITS_PER_SAMPLE,
    ): ByteArray {
        val dataSize = pcm.size
        val byteRate = sampleRate * channels * bitsPerSample / 8
        val blockAlign = channels * bitsPerSample / 8
        val header = ByteBuffer.allocate(WAV_HEADER_BYTES).order(ByteOrder.LITTLE_ENDIAN)
        header.put("RIFF".toByteArray(Charsets.US_ASCII))
        header.putInt(36 + dataSize)
        header.put("WAVE".toByteArray(Charsets.US_ASCII))
        header.put("fmt ".toByteArray(Charsets.US_ASCII))
        header.putInt(16)
        header.putShort(1.toShort())
        header.putShort(channels.toShort())
        header.putInt(sampleRate)
        header.putInt(byteRate)
        header.putShort(blockAlign.toShort())
        header.putShort(bitsPerSample.toShort())
        header.put("data".toByteArray(Charsets.US_ASCII))
        header.putInt(dataSize)
        return header.array() + pcm
    }

    const val WAV_HEADER_BYTES = 44
}

/** Testable capture seam over [AudioRecord] so cancellation can be exercised without a microphone. */
internal interface VoiceCapture {
    fun startRecording()

    fun read(buffer: ByteArray): Int

    fun stop()

    fun release()
}

private class AndroidVoiceCapture(
    private val record: AudioRecord,
) : VoiceCapture {
    @SuppressLint("MissingPermission")
    override fun startRecording() {
        record.startRecording()
    }

    override fun read(buffer: ByteArray): Int = record.read(buffer, 0, buffer.size)

    override fun stop() {
        record.stop()
    }

    override fun release() {
        record.release()
    }
}

@SuppressLint("MissingPermission")
private fun openAndroidMicrophone(): VoiceCapture? {
    val minBuffer = AudioRecord.getMinBufferSize(SAMPLE_RATE, CHANNEL_CONFIG, ENCODING)
    if (minBuffer <= 0) return null
    val bufferSize = max(minBuffer * 2, FRAME_BYTES * 2)
    val record =
        try {
            AudioRecord(
                MediaRecorder.AudioSource.MIC,
                SAMPLE_RATE,
                CHANNEL_CONFIG,
                ENCODING,
                bufferSize,
            )
        } catch (_: Exception) {
            return null
        }
    if (record.state != AudioRecord.STATE_INITIALIZED) {
        record.release()
        return null
    }
    return AndroidVoiceCapture(record)
}

/**
 * Records the microphone into a temporary 16 kHz mono WAV file in the app cache.
 *
 * The capture thread only collects PCM in memory; the WAV file is written by [stop] after the
 * thread has finished, under the recording's lock, and only when the recording was not cancelled.
 * [cancel] takes the same lock, marks the recording cancelled and deletes the file, so a temp
 * file exists only while [stop] hands it to its caller, who owns and deletes it. A stop that
 * times out, fails or is cancelled deletes the file itself.
 */
class AndroidVoiceRecorder internal constructor(
    private val cacheDir: File,
    private val captureFactory: () -> VoiceCapture?,
    private val stopJoinMillis: Long = STOP_JOIN_MILLIS,
) : VoiceRecorder {
    constructor(cacheDir: File) : this(cacheDir, ::openAndroidMicrophone)

    private class Recording(
        val capture: VoiceCapture,
        val file: File,
        val onOver: ((Boolean) -> Unit)?,
    ) {
        val stopRequested = AtomicBoolean(false)
        val finished = CountDownLatch(1)
        val released = AtomicBoolean(false)
        val lock = Any()

        /** Guarded by [lock]. */
        var cancelled = false

        @Volatile var pcm: ByteArray? = null

        fun stopCapture() {
            runCatching { capture.stop() }
        }

        fun releaseCapture() {
            if (released.compareAndSet(false, true)) runCatching { capture.release() }
        }

        /** Marks the recording cancelled and removes any file; returns once no writer holds it. */
        fun cancelAndDelete() {
            synchronized(lock) {
                cancelled = true
                runCatching { file.delete() }
            }
        }
    }

    private val lock = Any()

    /** Guarded by [lock]: the recording still capturing. */
    private var active: Recording? = null

    /** Guarded by [lock]: the recording a running [stop] is finishing. */
    private var stopping: Recording? = null

    override fun start(onOver: ((heardSpeech: Boolean) -> Unit)?): Boolean {
        synchronized(lock) {
            if (active != null || stopping != null) return false
        }
        purgeStaleFiles()
        val created = captureFactory() ?: return false
        val recording = Recording(created, File(cacheDir, "$FILE_PREFIX${UUID.randomUUID()}$FILE_SUFFIX"), onOver)
        synchronized(lock) {
            if (active != null || stopping != null) {
                recording.releaseCapture()
                return false
            }
            active = recording
        }
        Thread { capture(recording) }
            .apply {
                name = "biflok-voice-recorder"
                isDaemon = true
                start()
            }
        return true
    }

    private fun capture(recording: Recording) {
        val pcm = ByteArrayOutputStream()
        val buffer = ByteArray(FRAME_BYTES)
        var total = 0
        val silence = recording.onOver?.let { SilenceDetector() }
        try {
            recording.capture.startRecording()
            while (!recording.stopRequested.get() && total < MAX_PCM_BYTES) {
                val read = recording.capture.read(buffer)
                if (read > 0) {
                    pcm.write(buffer, 0, read)
                    total += read
                    if (silence?.isOver(buffer, read) == true) break
                } else if (read < 0) {
                    break
                }
            }
        } catch (_: Exception) {
            // A recording that fails keeps whatever was captured; empty audio yields no file.
        } finally {
            recording.stopCapture()
            recording.releaseCapture()
            recording.pcm = pcm.toByteArray()
            recording.finished.countDown()
            if (silence != null && !recording.stopRequested.get()) recording.onOver.invoke(silence.heardSpeech)
        }
    }

    override suspend fun stop(): File? {
        val recording =
            synchronized(lock) {
                val current = active ?: return null
                active = null
                stopping = current
                current
            }
        recording.stopRequested.set(true)
        recording.stopCapture()
        try {
            return withContext(Dispatchers.IO) { finish(recording) }
        } catch (error: Throwable) {
            recording.cancelAndDelete()
            throw error
        } finally {
            synchronized(lock) {
                if (stopping === recording) stopping = null
            }
        }
    }

    private fun finish(recording: Recording): File? {
        if (!recording.finished.await(stopJoinMillis, TimeUnit.MILLISECONDS)) {
            recording.cancelAndDelete()
            return null
        }
        val pcm = recording.pcm
        synchronized(recording.lock) {
            if (recording.cancelled || pcm == null || pcm.isEmpty()) {
                runCatching { recording.file.delete() }
                return null
            }
            return try {
                recording.file.writeBytes(WavEncoder.encode(pcm))
                recording.file
            } catch (_: Exception) {
                runCatching { recording.file.delete() }
                null
            }
        }
    }

    override fun cancel() {
        val recordings =
            synchronized(lock) {
                listOfNotNull(active, stopping).also {
                    active = null
                    stopping = null
                }
            }
        // Never join the capture thread here: onCleared runs on the main thread. Stopping the
        // capture unblocks its read; the thread never writes a file.
        recordings.forEach { recording ->
            recording.stopRequested.set(true)
            recording.cancelAndDelete()
            recording.stopCapture()
            recording.releaseCapture()
        }
    }

    /** Removes old WAV files left behind by a process that died mid-transcription. */
    private fun purgeStaleFiles() {
        val cutoff = System.currentTimeMillis() - STALE_FILE_MILLIS
        runCatching {
            cacheDir
                .listFiles { file ->
                    file.name.startsWith(FILE_PREFIX) &&
                        file.name.endsWith(FILE_SUFFIX) &&
                        file.lastModified() < cutoff
                }?.forEach { it.delete() }
        }
    }
}

private const val SAMPLE_RATE = WavEncoder.SAMPLE_RATE
private const val CHANNEL_CONFIG = AudioFormat.CHANNEL_IN_MONO
private const val ENCODING = AudioFormat.ENCODING_PCM_16BIT
private const val FRAME_BYTES = 3200
private const val MAX_SECONDS = 60
private const val MAX_PCM_BYTES = SAMPLE_RATE * 2 * MAX_SECONDS
private const val STOP_JOIN_MILLIS = 2_000L
private const val FILE_PREFIX = "voice-"
private const val FILE_SUFFIX = ".wav"
private const val STALE_FILE_MILLIS = 10 * 60 * 1000L
