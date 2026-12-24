package org.biflok.android.feature.mailtriage

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.ui.StatePillTone
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class MailTriageRepositoryTest {
    private lateinit var server: mockwebserver3.MockWebServer

    @Before
    fun setUp() {
        server = mockwebserver3.MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        server.close()
    }

    private fun repository(): MailTriageRepository =
        MailTriageRepository(
            ApiClient(
                serverUrl = "http://localhost:${server.port}",
                cookieJar = NoopCookieJar,
                enableLogging = false,
                retryDelayMillis = 1,
            ),
        )

    private fun fixture(name: String): String =
        checkNotNull(javaClass.classLoader?.getResource("fixtures/mailtriage/$name")) {
            "Missing mailtriage fixture: $name"
        }.readText()

    private fun enqueue(
        name: String,
        code: Int = 200,
    ) {
        server.enqueue(
            mockwebserver3.MockResponse
                .Builder()
                .code(code)
                .addHeader("Content-Type", "application/json")
                .body(fixture(name))
                .build(),
        )
    }

    private fun takeRequest(): mockwebserver3.RecordedRequest =
        checkNotNull(server.takeRequest(2, java.util.concurrent.TimeUnit.SECONDS)) {
            "No request reached MockWebServer"
        }

    private fun bodyOf(request: mockwebserver3.RecordedRequest): JsonObject =
        BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject

    private fun okItemDetail(outcome: Outcome<ItemDetailDto>): ItemDetailDto = (outcome as Outcome.Ok).value

    @Test
    fun overviewParsesFixtureAndUsesConsoleRoute() =
        runBlocking {
            enqueue("overview.json")

            val overview = (repository().overview() as Outcome.Ok).value

            assertEquals("7d", overview.range)
            assertEquals(2, overview.profiles.size)
            assertEquals("Personal mail", overview.profiles.first().name)
            assertEquals("active", overview.profiles.first().status)
            assertEquals("me@example.org / INBOX", overview.profiles.first().mailbox)
            assertFalse(overview.profiles.first().dryRun)
            assertEquals("Could not sign in to the mailbox.", overview.profiles.last().lastError)
            assertEquals(412, overview.totals.handled)
            assertEquals(361, overview.totals.notImportant)
            assertEquals(0.99, overview.totals.agreementRate ?: 0.0, 0.0001)
            assertEquals(2100L, overview.totals.medianLatencyMs)
            assertEquals(2, overview.byCategory.size)
            assertEquals(190, overview.byCategory.first().notImportant)
            assertEquals("2026-12-18", overview.timeline.first().bucket)
            assertEquals("news@shop.example", overview.topSenders.single().fromAddr)
            val attention = overview.attention.single()
            assertEquals(9001L, attention.id)
            assertEquals("upgraded", attention.decision)
            assertTrue(attention.upgraded)

            val request = takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail-triage/overview", request.url.encodedPath)
            assertEquals("7d", request.url.queryParameter("range"))
            assertNull(request.url.queryParameter("person"))
            assertNull(request.url.queryParameter("profile"))
        }

    @Test
    fun overviewSendsRangeProfileAndPerson() =
        runBlocking {
            enqueue("overview.json")

            repository().overview(range = "30d", profile = 2L, person = "alex")

            val request = takeRequest()
            assertEquals("/admin/api/mail-triage/overview", request.url.encodedPath)
            assertEquals("30d", request.url.queryParameter("range"))
            assertEquals("2", request.url.queryParameter("profile"))
            assertEquals("alex", request.url.queryParameter("person"))
        }

    @Test
    fun itemsPageParsesFixtureAndSendsKeysetFilters() =
        runBlocking {
            enqueue("items_page.json")

            val page =
                (
                    repository().items(
                        profile = 1L,
                        decision = "not_important",
                        category = "marketing",
                        query = "deals",
                        cursor = "MjAyNi0xMi0xOVQwODozMDowMFp8ODk5OQ",
                        limit = 20,
                    ) as Outcome.Ok
                ).value

            assertEquals(3, page.items.size)
            val first = page.items.first()
            assertEquals(9001L, first.id)
            assertEquals(1L, first.profileId)
            assertEquals("Ada", first.fromName)
            assertEquals("ada@example.net", first.fromAddr)
            assertEquals("important", first.decision)
            assertEquals(0.97, first.confidence ?: 0.0, 0.0001)
            assertEquals("personal", first.category)
            assertEquals("notified", first.action)
            assertEquals("gpt-test", first.modelName)

            val corrected = page.items[1]
            assertTrue(corrected.corrected)
            assertEquals("not_important", corrected.userVerdict)
            assertEquals("rule:0", corrected.decidedBy)
            assertNull(corrected.modelName)

            val pending = page.items[2]
            assertEquals("pending", pending.decision)
            assertNull(pending.sentAt)
            assertNull(pending.fromName)
            assertNull(pending.confidence)
            assertEquals("MjAyNi0xMi0xOVQwODozMDowMFp8ODk5OQ", page.nextCursor)

            val request = takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail-triage/items", request.url.encodedPath)
            assertEquals("1", request.url.queryParameter("profile"))
            assertEquals("not_important", request.url.queryParameter("decision"))
            assertEquals("marketing", request.url.queryParameter("category"))
            assertEquals("deals", request.url.queryParameter("q"))
            assertEquals("MjAyNi0xMi0xOVQwODozMDowMFp8ODk5OQ", request.url.queryParameter("cursor"))
            assertEquals("20", request.url.queryParameter("limit"))
            assertNull(request.url.queryParameter("person"))
            assertNull(request.url.queryParameter("since"))
        }

    @Test
    fun itemsDefaultsToFiftyAndCapsAtHundred() =
        runBlocking {
            enqueue("items_page_last.json")
            val empty = (repository().items() as Outcome.Ok).value
            // The server omits next_cursor when it is null; one row still parses the page shape.
            assertEquals(1, empty.items.size)
            assertNull(empty.nextCursor)
            assertEquals("50", takeRequest().url.queryParameter("limit"))

            enqueue("items_page_last.json")
            repository().items(limit = 500)
            assertEquals("100", takeRequest().url.queryParameter("limit"))
        }

    @Test
    fun itemDetailParsesFixtureWithDecisionsAndEvents() =
        runBlocking {
            enqueue("item_detail.json")

            val detail = (repository().item(9001L) as Outcome.Ok).value

            assertEquals(9001L, detail.id)
            assertEquals("upgraded", detail.decision)
            assertEquals("Lunch on Friday?", detail.subject)
            assertEquals("<abc123@example.net>", detail.messageId)
            assertEquals("me@example.org", detail.toAddr)
            assertEquals("text_plain", detail.bodySource)
            assertEquals("Are you free for lunch on Friday? Ada", detail.bodyExcerpt)
            assertEquals(listOf("example.net"), detail.linkHosts)
            assertEquals("A personal message from someone the user knows, with a concrete plan.", detail.reason)
            assertEquals("Ada asks about lunch on Friday.", detail.notification)
            assertEquals(false, detail.modelImportant)
            assertEquals("primary", detail.modelRole)
            assertEquals(55L, detail.jobId)
            assertEquals(1, detail.attempts)
            assertEquals(1830L, detail.latencyMs)
            assertEquals(JsonPrimitive(true), detail.notifyDetail["matrix"]?.jsonObject?.get("ok"))
            assertEquals(1, detail.decisions.size)
            val decision = detail.decisions.single()
            assertEquals(7001L, decision.id)
            assertEquals("initial", decision.kind)
            assertTrue(decision.applied)
            assertTrue(decision.upgraded)
            assertEquals(3, detail.events.size)
            assertEquals("notified", detail.events.last().kind)
            val notifiedEvent = detail.events.last()
            val channels = notifiedEvent.detail["channels"]?.jsonArray
            assertEquals(JsonPrimitive("matrix"), channels?.single())

            val request = takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail-triage/items/9001", request.url.encodedPath)
        }

    @Test
    fun deferredItemDetailParsesNulls() =
        runBlocking {
            enqueue("item_detail_deferred.json")

            val detail = (repository().item(9002L) as Outcome.Ok).value

            assertEquals("deferred", detail.decision)
            assertEquals("deferred", detail.state)
            assertNull(detail.important)
            assertNull(detail.bodyExcerpt)
            assertNull(detail.notification)
            assertEquals(12, detail.attempts)
            assertEquals("classify", detail.retryPhase)
            assertEquals("The model did not answer in time.", detail.lastError)
            assertTrue(detail.decisions.isEmpty())
            assertEquals(1, detail.events.size)
        }

    @Test
    fun profilesParseFixtureAndPostBodyForCreate() =
        runBlocking {
            enqueue("profiles.json")
            val profiles = (repository().profiles(person = "hugo") as Outcome.Ok).value
            assertEquals(2, profiles.size)
            val personal = profiles.first()
            assertEquals(1L, personal.id)
            assertEquals("hugo", personal.personKey)
            assertEquals(4L, personal.accountId)
            assertEquals("INBOX", personal.folder)
            assertEquals("Personal", personal.account?.label)
            assertEquals("me@example.org", personal.account?.username)
            assertEquals(7712L, personal.cursor?.uidvalidity)
            assertEquals(55012L, personal.cursor?.lastSeenUid)
            assertEquals(0.8, personal.uncertainThreshold, 0.0001)
            assertEquals(listOf("matrix"), personal.channels)
            assertEquals(3, personal.version)
            assertEquals(2, personal.rules.size)
            val firstRule = personal.rules.first()
            assertEquals("news.shop.example", firstRule.match.fromDomain)
            assertEquals("not_important", firstRule.`then`)
            val lastRule = personal.rules.last()
            assertEquals("(?i)statement", lastRule.match.subjectRegex)

            val removed = profiles.last()
            assertNull(removed.account)
            assertNull(removed.accountId)
            assertEquals("error", removed.status)
            assertTrue(removed.outageAlerted)

            val request = takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail-triage/profiles", request.url.encodedPath)
            assertEquals("hugo", request.url.queryParameter("person"))

            enqueue("profile.json")
            val created =
                (repository().createProfile(NewProfileRequest(accountId = 4L, name = "New mailbox")) as Outcome.Ok).value
            assertEquals(4L, created.id)
            assertEquals("dry_run", created.status)

            val post = takeRequest()
            assertEquals("POST", post.method)
            assertEquals("/admin/api/mail-triage/profiles", post.url.encodedPath)
            assertEquals(JsonPrimitive(4), bodyOf(post)["account_id"])
            assertEquals(JsonPrimitive("New mailbox"), bodyOf(post)["name"])
            // BiflokJson omits explicit nulls, so an unset folder is simply absent.
            assertFalse(bodyOf(post).containsKey("folder"))
        }

    @Test
    fun createProfileSendsEveryOptionalFieldWhenSet() =
        runBlocking {
            enqueue("profile.json")
            val update =
                NewProfileRequest(
                    accountId = 4L,
                    name = "New mailbox",
                    folder = "INBOX",
                    enabled = false,
                    dryRun = false,
                    pollSeconds = 120,
                    backfillUnreadDays = 3,
                    trustedSenders = "ada@example.net",
                    importantRules = MailTriageCriteria.IMPORTANT_RULES,
                    notImportantRules = "Newsletters",
                    extraInstructions = "Be strict.",
                    offerInterests = "keyboards",
                    rules = listOf(MailTriageRuleDto(match = RuleMatchDto(fromDomain = "shop.example"), `then` = "not_important")),
                    uncertainThreshold = 0.85,
                    markImportantRead = false,
                    skipIfRead = false,
                    fetchImages = true,
                    trustedAlwaysImportant = true,
                    maxAttempts = 20,
                    retrySeconds = 300,
                    maxBodyChars = 20000,
                    modelRole = "fallback",
                    channels = listOf("matrix", "ntfy"),
                    retentionDays = 90,
                    excerptRetentionDays = 7,
                )

            val created = (repository().createProfile(update) as Outcome.Ok).value
            assertEquals(4L, created.id)

            val post = takeRequest()
            assertEquals("POST", post.method)
            assertEquals("/admin/api/mail-triage/profiles", post.url.encodedPath)
            val body = bodyOf(post)
            assertEquals(JsonPrimitive(4), body["account_id"])
            assertEquals(JsonPrimitive("New mailbox"), body["name"])
            assertEquals(JsonPrimitive("INBOX"), body["folder"])
            assertEquals(JsonPrimitive(false), body["enabled"])
            assertEquals(JsonPrimitive(false), body["dry_run"])
            assertEquals(JsonPrimitive(120), body["poll_seconds"])
            assertEquals(JsonPrimitive(3), body["backfill_unread_days"])
            assertEquals(JsonPrimitive("ada@example.net"), body["trusted_senders"])
            assertEquals(JsonPrimitive(MailTriageCriteria.IMPORTANT_RULES), body["important_rules"])
            assertEquals(JsonPrimitive("Newsletters"), body["not_important_rules"])
            assertEquals(JsonPrimitive("Be strict."), body["extra_instructions"])
            assertEquals(JsonPrimitive("keyboards"), body["offer_interests"])
            val rule = checkNotNull(body["rules"]).jsonArray.single().jsonObject
            assertEquals(JsonPrimitive("shop.example"), checkNotNull(rule["match"]).jsonObject["from_domain"])
            assertEquals(JsonPrimitive("not_important"), rule["then"])
            assertEquals(JsonPrimitive(0.85), body["uncertain_threshold"])
            assertEquals(JsonPrimitive(false), body["mark_important_read"])
            assertEquals(JsonPrimitive(false), body["skip_if_read"])
            assertEquals(JsonPrimitive(true), body["fetch_images"])
            assertEquals(JsonPrimitive(true), body["trusted_always_important"])
            assertEquals(JsonPrimitive(20), body["max_attempts"])
            assertEquals(JsonPrimitive(300), body["retry_seconds"])
            assertEquals(JsonPrimitive(20000), body["max_body_chars"])
            assertEquals(JsonPrimitive("fallback"), body["model_role"])
            assertEquals(2, checkNotNull(body["channels"]).jsonArray.size)
            assertEquals(JsonPrimitive(90), body["retention_days"])
            assertEquals(JsonPrimitive(7), body["excerpt_retention_days"])
        }

    @Test
    fun defaultCriteriaEqualTheServerDefaults() {
        assertEquals("", MailTriageCriteria.TRUSTED_SENDERS)
        assertEquals("", MailTriageCriteria.EXTRA_INSTRUCTIONS)
        assertEquals("", MailTriageCriteria.OFFER_INTERESTS)
        assertTrue(MailTriageCriteria.IMPORTANT_RULES.startsWith("Personal messages written by a real person"))
        assertTrue(MailTriageCriteria.IMPORTANT_RULES.endsWith("urgent work or family matters."))
        assertTrue(MailTriageCriteria.NOT_IMPORTANT_RULES.startsWith("Newsletters and digests;"))
        assertTrue(MailTriageCriteria.NOT_IMPORTANT_RULES.endsWith("spam, phishing and scams."))
    }

    @Test
    fun updateProfilePutsOnlyChangedFieldsWithVersion() =
        runBlocking {
            enqueue("profile_updated.json")

            val update =
                ProfileUpdateRequest(
                    version = 3,
                    dryRun = false,
                    uncertainThreshold = 0.9,
                    channels = listOf("matrix"),
                    importantRules = "Personal messages.",
                )
            val saved = (repository().updateProfile(1L, update) as Outcome.Ok).value

            assertEquals(1L, saved.id)
            assertEquals(4, saved.version)
            assertFalse(saved.dryRun)
            assertEquals(0.9, saved.uncertainThreshold, 0.0001)
            assertEquals(listOf("matrix"), saved.channels)
            assertEquals("Personal messages.", saved.importantRules)

            val put = takeRequest()
            assertEquals("PUT", put.method)
            assertEquals("/admin/api/mail-triage/profiles/1", put.url.encodedPath)
            val body = bodyOf(put)
            assertEquals(JsonPrimitive(3), body["version"])
            assertEquals(JsonPrimitive(false), body["dry_run"])
            assertEquals(JsonPrimitive(0.9), body["uncertain_threshold"])
            assertEquals(JsonPrimitive("Personal messages."), body["important_rules"])
            assertEquals(JsonPrimitive("matrix"), checkNotNull(body["channels"]).jsonArray.single())
            // Unset fields are omitted so the server keeps their stored values.
            assertFalse(body.containsKey("name"))
            assertFalse(body.containsKey("rules"))
            assertFalse(body.containsKey("account_id"))
        }

    @Test
    fun updateProfileMapsStaleVersionToConflict() =
        runBlocking {
            enqueue("error_409.json", code = 409)

            val outcome = repository().updateProfile(1L, ProfileUpdateRequest(version = 2, dryRun = true))

            val error = (outcome as Outcome.Err).error as ApiError.Conflict
            assertEquals("Someone changed this profile since you loaded it. Reload and try again.", error.message)
            assertEquals(JsonPrimitive(4), error.detail?.jsonObject?.get("version"))
            assertEquals("/admin/api/mail-triage/profiles/1", takeRequest().url.encodedPath)
        }

    @Test
    fun correctSendsVerdictAndNote() =
        runBlocking {
            enqueue("item_detail.json")

            val detail = okItemDetail(repository().correct(9001L, verdict = "not_important", note = "Newsletter"))

            assertEquals(9001L, detail.id)

            val request = takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/mail-triage/items/9001/correct", request.url.encodedPath)
            assertEquals(JsonPrimitive("not_important"), bodyOf(request)["verdict"])
            assertEquals(JsonPrimitive("Newsletter"), bodyOf(request)["note"])
            assertFalse(bodyOf(request).containsKey("mark_unread"))
        }

    @Test
    fun applyRetryMarkUnreadAndPollHitTheirRoutes() =
        runBlocking {
            enqueue("item_detail.json")
            okItemDetail(repository().applyDecision(9001L, decisionId = 3L))
            assertEquals("/admin/api/mail-triage/items/9001/decisions/3/apply", takeRequest().url.encodedPath)

            enqueue("item_detail.json")
            okItemDetail(repository().retry(9001L))
            assertEquals("/admin/api/mail-triage/items/9001/retry", takeRequest().url.encodedPath)

            enqueue("item_detail.json")
            okItemDetail(repository().markUnread(9001L))
            assertEquals("/admin/api/mail-triage/items/9001/mark-unread", takeRequest().url.encodedPath)

            enqueue("poll_queued.json")
            val queued = (repository().pollProfile(1L) as Outcome.Ok).value
            assertEquals(true, queued.queued)
            assertEquals("/admin/api/mail-triage/profiles/1/poll", takeRequest().url.encodedPath)
        }

    @Test
    fun rerunParsesDecisionAndMapsErrors() =
        runBlocking {
            val repo = repository()

            enqueue("decision_rerun.json")
            val decision = (repo.rerun(9001L) as Outcome.Ok).value
            assertEquals(3L, decision.id)
            assertEquals("rerun", decision.kind)
            assertFalse(decision.applied)
            assertEquals(0.88, decision.confidence ?: 0.0, 0.0001)
            assertEquals("newsletter", decision.category)
            assertEquals("/admin/api/mail-triage/items/9001/rerun", takeRequest().url.encodedPath)

            enqueue("error_401.json", code = 401)
            assertEquals(Outcome.Err(ApiError.Unauthorized), repo.overview())

            enqueue("error_403.json", code = 403)
            assertEquals(
                Outcome.Err(ApiError.Forbidden("You can only see your own mailboxes")),
                repo.profiles(person = "someone-else"),
            )

            enqueue("error_404.json", code = 404)
            assertEquals(Outcome.Err(ApiError.NotFound), repo.item(123L))

            enqueue("error_409.json", code = 409)
            val conflict = repo.correct(9001L, verdict = "important") as Outcome.Err
            val conflictError = conflict.error as ApiError.Conflict
            assertEquals("Someone changed this profile since you loaded it. Reload and try again.", conflictError.message)
            assertEquals(JsonPrimitive(4), conflictError.detail?.jsonObject?.get("version"))

            enqueue("error_422.json", code = 422)
            assertEquals(
                Outcome.Err(ApiError.Validation("String should have at least 1 character")),
                repo.createProfile(NewProfileRequest(accountId = 4L, name = "")),
            )
        }

    @Test
    fun networkFailureMapsToOffline() =
        runBlocking {
            val repo = repository()
            server.close()

            assertEquals(Outcome.Err(ApiError.Offline), repo.overview())
            assertEquals(Outcome.Err(ApiError.Offline), repo.item(1L))
        }

    @Test
    fun decisionLabelsCoverEveryDecision() {
        assertEquals("Important", decisionDisplay("important").label)
        assertEquals(StatePillTone.Info, decisionDisplay("important").tone)
        assertEquals("Not important", decisionDisplay("not_important").label)
        assertEquals(StatePillTone.Waiting, decisionDisplay("upgraded").tone)
        assertEquals("Needs review", decisionDisplay("deferred").label)
        assertEquals(StatePillTone.Failed, decisionDisplay("deferred").tone)
        assertEquals("Skipped", decisionDisplay("skipped").label)
        assertEquals("Pending", decisionDisplay("pending").label)
        assertEquals("Unknown", decisionDisplay(null).label)
        assertEquals("Weird", decisionDisplay("Weird").label)
    }

    @Test
    fun confidencePctRoundsToOneDecimal() {
        assertEquals("97%", confidencePct(0.97))
        assertEquals("100%", confidencePct(1.0))
        assertEquals("0%", confidencePct(0.0))
        assertEquals("80%", confidencePct(0.8))
        assertEquals("74.5%", confidencePct(0.745))
        assertEquals("—", confidencePct(null))
    }

    @Test
    fun actionCategoryAndStatusLabels() {
        assertEquals("Marked read", actionLabel("marked_read"))
        assertEquals("Alert sent", actionLabel("notified"))
        assertEquals("Alert failed", actionLabel("notified_failed"))
        assertEquals("No action", actionLabel("none"))
        assertEquals("Personal", categoryLabel("personal"))
        assertEquals("Uncategorised", categoryLabel(null))
        assertEquals("Active", profileStatusDisplay("active").label)
        assertEquals(StatePillTone.Info, profileStatusDisplay("dry_run").tone)
        assertEquals(StatePillTone.Failed, profileStatusDisplay("error").tone)
        assertEquals(StatePillTone.Idle, profileStatusDisplay("paused").tone)
        assertEquals("Last 7 days", rangeLabel("7d"))
        assertEquals("Ada <ada@example.net>", senderLabel("Ada", "ada@example.net"))
        assertEquals("ada@example.net", senderLabel(null, "ada@example.net"))
    }

    private object NoopCookieJar : CookieJar {
        override fun saveFromResponse(
            url: HttpUrl,
            cookies: List<Cookie>,
        ) = Unit

        override fun loadForRequest(url: HttpUrl): List<Cookie> = emptyList()
    }
}
