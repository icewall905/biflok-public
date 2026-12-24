package org.biflok.android.feature.chat

import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File
import java.nio.file.Files
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class VoiceRecorderTest {
    private lateinit var directory: File

    @Before
    fun setUp() {
        directory = Files.createTempDirectory("biflok-voice").toFile()
    }

    @After
    fun tearDown() {
        directory.deleteRecursively()
    }

    private fun files(): List<File> = directory.listFiles().orEmpty().toList()

    private fun awaitNoFiles() {
        val deadline = System.currentTimeMillis() + 2_000
        while (files().isNotEmpty() && System.currentTimeMillis() < deadline) Thread.sleep(10)
    }

    @Test
    fun cancelSignalsAndReleasesWithoutBlockingCallerWhileWorkerIsStuck() {
        val capture = BlockingVoiceCapture()
        try {
            val recorder = AndroidVoiceRecorder(directory, { capture })
            assertTrue(recorder.start())
            assertTrue(capture.readStarted.await(2, TimeUnit.SECONDS))

            val startedAt = System.nanoTime()
            recorder.cancel()
            val elapsedMillis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startedAt)

            assertTrue("cancel blocked caller for $elapsedMillis ms", elapsedMillis < 1_000)
            assertTrue(capture.stopped.get() >= 1)
            assertEquals(1, capture.released.get())

            capture.releaseWorker.countDown()
            awaitNoFiles()
            assertTrue(files().isEmpty())
            assertEquals(1, capture.released.get())
        } finally {
            capture.releaseWorker.countDown()
        }
    }

    @Test
    fun stopReturnsWavThatOnlyTheCallerOwns() =
        runBlocking {
            val capture = StreamingVoiceCapture()
            val recorder = AndroidVoiceRecorder(directory, { capture })
            assertTrue(recorder.start())
            assertTrue(capture.readStarted.await(2, TimeUnit.SECONDS))

            val file = recorder.stop()

            assertNotNull(file)
            assertTrue(file!!.isFile)
            assertTrue(file.length() > WavEncoder.WAV_HEADER_BYTES)
            assertEquals(listOf(file), files())
            recorder.cancel()
            assertTrue("cancel after stop must not touch the caller's file", file.isFile)
            file.delete()
            assertTrue(files().isEmpty())
        }

    @Test
    fun listeningReportsSilenceAndLeavesTheRecordingToStop() =
        runBlocking {
            val over = CountDownLatch(1)
            var heard: Boolean? = null
            val recorder = AndroidVoiceRecorder(directory, { StreamingVoiceCapture() })
            assertTrue(
                recorder.start {
                    heard = it
                    over.countDown()
                },
            )
            assertTrue(over.await(5, TimeUnit.SECONDS))
            assertEquals(false, heard)
            assertNotNull(recorder.stop())
        }

    @Test
    fun stopThatTimesOutLeavesNoFileWhenTheWorkerFinishesLater() =
        runBlocking {
            val capture = BlockingVoiceCapture(returnAfterRelease = 3200)
            val recorder = AndroidVoiceRecorder(directory, { capture }, stopJoinMillis = 50)
            assertTrue(recorder.start())
            assertTrue(capture.readStarted.await(2, TimeUnit.SECONDS))

            assertNull(recorder.stop())

            capture.releaseWorker.countDown()
            assertTrue(capture.workerDone.await(2, TimeUnit.SECONDS))
            Thread.sleep(50)
            assertTrue(files().isEmpty())
        }

    @Test
    fun cancelDuringStopLeavesNoFile() =
        runBlocking {
            val capture = BlockingVoiceCapture(returnAfterRelease = 3200)
            val recorder = AndroidVoiceRecorder(directory, { capture })
            assertTrue(recorder.start())
            assertTrue(capture.readStarted.await(2, TimeUnit.SECONDS))

            val stop = async(Dispatchers.IO, start = CoroutineStart.UNDISPATCHED) { recorder.stop() }
            recorder.cancel()
            capture.releaseWorker.countDown()
            val file = stop.await()

            assertNull(file)
            assertTrue(files().isEmpty())
        }

    @Test
    fun concurrentStopAndCancelNeverOrphanATempFile() =
        runBlocking {
            repeat(40) { round ->
                val capture = StreamingVoiceCapture()
                val recorder = AndroidVoiceRecorder(directory, { capture })
                assertTrue(recorder.start())
                assertTrue(capture.readStarted.await(2, TimeUnit.SECONDS))
                val gate = CountDownLatch(1)
                val stop =
                    async(Dispatchers.IO) {
                        gate.await()
                        recorder.stop()
                    }
                val cancel =
                    launch(Dispatchers.IO) {
                        gate.await()
                        recorder.cancel()
                    }
                gate.countDown()
                val file = stop.await()
                cancel.join()
                // The caller owns whatever stop returned; anything else must already be gone.
                file?.delete()
                assertTrue("round $round left ${files()}", files().isEmpty())
            }
        }

    @Test
    fun coroutineCancelledWhileStoppingLeavesNoFile() =
        runBlocking {
            val capture = BlockingVoiceCapture(returnAfterRelease = 3200)
            val recorder = AndroidVoiceRecorder(directory, { capture })
            assertTrue(recorder.start())
            assertTrue(capture.readStarted.await(2, TimeUnit.SECONDS))

            val stop = launch(Dispatchers.IO) { recorder.stop() }
            Thread.sleep(50)
            stop.cancel()
            capture.releaseWorker.countDown()
            stop.join()

            assertTrue(files().isEmpty())
        }

    @Test
    fun captureFailureYieldsNoFile() =
        runBlocking {
            val capture = FailingVoiceCapture()
            val recorder = AndroidVoiceRecorder(directory, { capture })
            assertTrue(recorder.start())

            assertNull(recorder.stop())
            assertTrue(files().isEmpty())
            assertEquals(1, capture.released.get())
        }

    @Test
    fun startRefusedWhileRecordingAndAllowedAfterStop() =
        runBlocking {
            val recorder = AndroidVoiceRecorder(directory, { StreamingVoiceCapture() })
            assertTrue(recorder.start())
            assertTrue(!recorder.start())
            recorder.stop()?.delete()
            assertTrue(recorder.start())
            recorder.cancel()
            awaitNoFiles()
            assertTrue(files().isEmpty())
        }
}

private class BlockingVoiceCapture(
    private val returnAfterRelease: Int = -1,
) : VoiceCapture {
    val readStarted = CountDownLatch(1)
    val releaseWorker = CountDownLatch(1)
    val workerDone = CountDownLatch(1)
    val stopped = AtomicInteger()
    val released = AtomicInteger()
    private val returned = AtomicBoolean(false)

    override fun startRecording() = Unit

    override fun read(buffer: ByteArray): Int {
        readStarted.countDown()
        releaseWorker.await(5, TimeUnit.SECONDS)
        if (returnAfterRelease > 0 && returned.compareAndSet(false, true)) {
            buffer.fill(1)
            return minOf(returnAfterRelease, buffer.size)
        }
        return -1
    }

    override fun stop() {
        stopped.incrementAndGet()
    }

    override fun release() {
        released.incrementAndGet()
        workerDone.countDown()
    }
}

private class StreamingVoiceCapture : VoiceCapture {
    val readStarted = CountDownLatch(1)

    override fun startRecording() = Unit

    override fun read(buffer: ByteArray): Int {
        readStarted.countDown()
        Thread.sleep(1)
        buffer.fill(2)
        return buffer.size
    }

    override fun stop() = Unit

    override fun release() = Unit
}

private class FailingVoiceCapture : VoiceCapture {
    val released = AtomicInteger()

    override fun startRecording(): Unit = throw IllegalStateException("no microphone")

    override fun read(buffer: ByteArray): Int = -1

    override fun stop() = Unit

    override fun release() {
        released.incrementAndGet()
    }
}
