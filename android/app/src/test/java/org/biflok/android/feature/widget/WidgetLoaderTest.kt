package org.biflok.android.feature.widget

import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import kotlinx.coroutines.runBlocking
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.RecordedRequest
import org.biflok.android.feature.today.TodayTestHarness
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.time.Instant

class WidgetLoaderTest {
    @get:Rule val folder = TemporaryFolder()

    private val harness = TodayTestHarness()
    private val now = Instant.parse("2026-12-22T11:00:00Z")
    private val loader = WidgetLoader(harness.apiClient()) { now }
    private val asked = mutableListOf<String>()

    @After fun close() = harness.close()

    private fun answer(routes: Map<String, Pair<Int, String>>) {
        harness.server.dispatcher =
            object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.url.encodedPath.removePrefix("/admin/api/")
                    synchronized(asked) { asked += path }
                    val (code, body) = routes[path] ?: (404 to "{}")
                    return MockResponse
                        .Builder()
                        .code(code)
                        .addHeader("Content-Type", "application/json")
                        .body(body)
                        .build()
                }
            }
    }

    @Test
    fun oneBrokenMailboxDoesNotHideTheOther() =
        runBlocking {
            answer(
                mapOf(
                    "mail/accounts" to (200 to """[{"id":1},{"id":2}]"""),
                    "mail/accounts/1/messages" to (503 to "{}"),
                    "mail/accounts/2/messages" to
                        (200 to """{"messages":[{"uid":4,"folder":"INBOX","from_name":"Anna","subject":"Hi","unread":true}]}"""),
                ),
            )
            val snapshot = loader.load(WidgetKind.Mail, null)
            assertEquals(listOf("Anna"), snapshot.rows.map { it.title })
            assertNull(snapshot.problem)
            assertEquals(now.toEpochMilli(), snapshot.updatedAt)
        }

    @Test
    fun aFailedLoadKeepsTheOldRowsAndTheirTime() =
        runBlocking {
            answer(mapOf("hive/live" to (500 to """{"detail":"Down"}""")))
            val old = WidgetSnapshot(headline = "1 working", rows = listOf(WidgetRow("Ada", link = "biflok://hive")), updatedAt = 7)
            assertEquals(old.copy(problem = "Down"), loader.load(WidgetKind.Hive, old))
        }

    @Test
    fun aRefusalOrExpiryDropsTheOldRows() =
        runBlocking {
            val old = WidgetSnapshot(rows = listOf(WidgetRow("Ada", link = "biflok://hive")))
            answer(mapOf("hive/live" to (403 to "{}")))
            assertTrue(loader.load(WidgetKind.Hive, old).rows.isEmpty())
            answer(mapOf("hive/live" to (401 to "{}")))
            assertTrue(loader.load(WidgetKind.Hive, old).signedOut)
        }

    @Test
    fun overviewShowsWithoutTheCountsThisPersonMayNotSee() =
        runBlocking {
            answer(mapOf("me/overview" to (200 to """{"today":{"reminders_due_today":2},"weather":{"summary":"Rain","temp_c":3.6}}""")))
            val snapshot = loader.load(WidgetKind.Overview, null)
            assertEquals("4° Rain", snapshot.headline)
            assertEquals(listOf("Reminders", "Packages"), snapshot.stats.map { it.label })
        }

    @Test
    fun everyKindAsksOnlyForWhatItShowsAndSurvivesAnEmptyServer() =
        runBlocking {
            answer(emptyMap())
            WidgetKind.entries.forEach { kind ->
                asked.clear()
                val snapshot = loader.load(kind, null)
                assertTrue("$kind asked nothing", asked.isNotEmpty())
                assertTrue("$kind asked $asked", asked.size <= 4)
                assertTrue("$kind", snapshot.rows.isEmpty() && snapshot.problem != null)
            }
        }

    @Test
    fun aLoadFromBeforeSignOutIsNotSaved() =
        runBlocking {
            val store = WidgetStore(PreferenceDataStoreFactory.create { File(folder.root, "widgets.preferences_pb") })
            store.save(WidgetKind.Mail, WidgetSnapshot(headline = "1 unread"))
            assertEquals("1 unread", store.read(WidgetKind.Mail)?.headline)
            val session = store.currentSession()
            store.signOut()
            store.save(WidgetKind.Mail, WidgetSnapshot(headline = "2 unread"), session)
            assertEquals(WidgetSnapshot(signedOut = true), store.read(WidgetKind.Mail))
        }
}
