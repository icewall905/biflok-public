package org.biflok.android.core.net

import app.cash.turbine.test
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.util.concurrent.TimeUnit

class ReachabilityTest {
    private class FakeNetworkStatus(
        var validated: Boolean,
    ) : NetworkStatus {
        var checks: Int = 0
            private set

        override fun hasValidatedNetwork(): Boolean {
            checks += 1
            return validated
        }
    }

    private class FakeHealthProbe(
        var healthy: Boolean,
        var failure: Exception? = null,
    ) : HealthProbe {
        val probedUrls = mutableListOf<String>()

        override suspend fun isHealthy(serverUrl: String): Boolean {
            probedUrls += serverUrl
            failure?.let { throw it }
            return healthy
        }
    }

    @Test
    fun startsOfflineBeforeFirstProbe() {
        val reachability =
            Reachability(
                networkStatus = FakeNetworkStatus(true),
                healthProbe = FakeHealthProbe(true),
            )
        assertEquals(ReachabilityState.Offline, reachability.state.value)
    }

    @Test
    fun noValidatedNetworkReportsOfflineWithoutProbingHealthz() =
        runBlocking {
            val network = FakeNetworkStatus(validated = false)
            val probe = FakeHealthProbe(healthy = true)
            val reachability =
                Reachability(
                    networkStatus = network,
                    healthProbe = probe,
                    serverUrlProvider = { "https://biflok.example" },
                )

            assertEquals(ReachabilityState.Offline, reachability.refresh())
            assertEquals(ReachabilityState.Offline, reachability.state.value)
            assertEquals(1, network.checks)
            assertTrue(probe.probedUrls.isEmpty())
        }

    @Test
    fun networkPresentWithFailedHealthzReportsUnreachable() =
        runBlocking {
            val network = FakeNetworkStatus(validated = true)
            val probe = FakeHealthProbe(healthy = false)
            val reachability =
                Reachability(
                    networkStatus = network,
                    healthProbe = probe,
                    serverUrlProvider = { "https://biflok.example" },
                )

            assertEquals(ReachabilityState.Unreachable, reachability.refresh())
            assertEquals(ReachabilityState.Unreachable, reachability.state.value)
            assertEquals(listOf("https://biflok.example"), probe.probedUrls)
        }

    @Test
    fun networkPresentWithHealthyHealthzReportsOnline() =
        runBlocking {
            val probe = FakeHealthProbe(healthy = true)
            val reachability =
                Reachability(
                    networkStatus = FakeNetworkStatus(validated = true),
                    healthProbe = probe,
                    serverUrlProvider = { "http://192.0.2.166:5992" },
                )

            assertEquals(ReachabilityState.Online, reachability.refresh())
            assertEquals(ReachabilityState.Online, reachability.state.value)
            assertEquals(listOf("http://192.0.2.166:5992"), probe.probedUrls)
        }

    @Test
    fun healthProbeExceptionReportsUnreachable() =
        runBlocking {
            val reachability =
                Reachability(
                    networkStatus = FakeNetworkStatus(validated = true),
                    healthProbe = FakeHealthProbe(healthy = true, failure = IOException("timeout")),
                    serverUrlProvider = { "https://biflok.example" },
                )

            assertEquals(ReachabilityState.Unreachable, reachability.refresh())
            assertEquals(ReachabilityState.Unreachable, reachability.state.value)
        }

    @Test
    fun stateFlowPublishesTransitions() =
        runBlocking {
            val network = FakeNetworkStatus(validated = false)
            val probe = FakeHealthProbe(healthy = false)
            val reachability =
                Reachability(
                    networkStatus = network,
                    healthProbe = probe,
                    serverUrlProvider = { "https://biflok.example" },
                )

            reachability.state.test {
                assertEquals(ReachabilityState.Offline, awaitItem())

                network.validated = true
                assertEquals(ReachabilityState.Unreachable, reachability.refresh())
                assertEquals(ReachabilityState.Unreachable, awaitItem())

                probe.healthy = true
                assertEquals(ReachabilityState.Online, reachability.refresh())
                assertEquals(ReachabilityState.Online, awaitItem())

                cancelAndIgnoreRemainingEvents()
            }
        }

    @Test
    fun retryReProbesHealthz() =
        runBlocking {
            val probe = FakeHealthProbe(healthy = false)
            val reachability =
                Reachability(
                    networkStatus = FakeNetworkStatus(validated = true),
                    healthProbe = probe,
                    serverUrlProvider = { "https://biflok.example" },
                )

            reachability.retry(this).join()
            assertEquals(ReachabilityState.Unreachable, reachability.state.value)
            assertEquals(1, probe.probedUrls.size)

            probe.healthy = true
            reachability.retry(this).join()
            assertEquals(ReachabilityState.Online, reachability.state.value)
            assertEquals(2, probe.probedUrls.size)
        }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun pollReProbesPeriodicallyUntilCancelled() =
        runTest {
            val probe = FakeHealthProbe(healthy = true)
            val reachability =
                Reachability(
                    networkStatus = FakeNetworkStatus(validated = true),
                    healthProbe = probe,
                    serverUrlProvider = { "https://biflok.example" },
                    probeIntervalMillis = 1_000L,
                )

            val job = launch { reachability.poll() }
            runCurrent()
            assertEquals(ReachabilityState.Online, reachability.state.value)
            assertEquals(1, probe.probedUrls.size)

            probe.healthy = false
            advanceTimeBy(1_000L)
            runCurrent()
            assertEquals(ReachabilityState.Unreachable, reachability.state.value)
            assertEquals(2, probe.probedUrls.size)

            job.cancel()
        }
}

class OkHttpHealthProbeTest {
    private lateinit var server: MockWebServer
    private lateinit var client: OkHttpClient

    @Test
    fun buildsHealthzUrlFromServerRootsAndAdminApi() {
        assertEquals(
            "https://biflok.example/healthz",
            OkHttpHealthProbe.healthzUrl("https://biflok.example")?.toString(),
        )
        assertEquals(
            "https://biflok.example/healthz",
            OkHttpHealthProbe.healthzUrl("https://biflok.example/admin/api/")?.toString(),
        )
        assertEquals(
            "http://192.0.2.166:5992/healthz",
            OkHttpHealthProbe.healthzUrl("http://192.0.2.166:5992/")?.toString(),
        )
        assertNull(OkHttpHealthProbe.healthzUrl("not a url"))
        assertNull(OkHttpHealthProbe.healthzUrl("  "))
    }

    @Test
    fun reportsHealthyOn200WithoutCookies() =
        runBlocking {
            server = MockWebServer()
            server.start()
            client = OkHttpClient.Builder().build()
            try {
                server.enqueue(
                    MockResponse
                        .Builder()
                        .code(200)
                        .body("""{"status":"ok"}""")
                        .build(),
                )
                val probe = OkHttpHealthProbe(client)

                assertTrue(probe.isHealthy(server.url("/").toString()))

                val request = server.takeRequest(2, TimeUnit.SECONDS)!!
                assertEquals("GET", request.method)
                assertEquals("/healthz", request.url.encodedPath)
                assertNull(request.headers["Cookie"])
            } finally {
                client.dispatcher.executorService.shutdown()
                server.close()
            }
        }

    @Test
    fun reportsUnhealthyOn503AndConnectionFailure() =
        runBlocking {
            server = MockWebServer()
            server.start()
            client = OkHttpClient.Builder().build()
            try {
                server.enqueue(
                    MockResponse
                        .Builder()
                        .code(503)
                        .body("""{"detail":"Database unavailable"}""")
                        .build(),
                )
                server.enqueue(
                    MockResponse
                        .Builder()
                        .onResponseStart(mockwebserver3.SocketEffect.CloseSocket())
                        .build(),
                )
                val probe = OkHttpHealthProbe(client)
                val url = server.url("/").toString()

                assertFalse(probe.isHealthy(url))
                assertFalse(probe.isHealthy(url))
            } finally {
                client.dispatcher.executorService.shutdown()
                server.close()
            }
        }
}
