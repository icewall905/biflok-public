package org.biflok.android.feature.hive

import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome

/**
 * Reads the Hive through the same console routes the web app uses. Admin and non-admin
 * hive lists use different endpoints; this repository never widens what the server returns.
 */
class HiveRepository(
    private val apiClient: ApiClient,
) {
    private val api: HiveApi by lazy { apiClient.create(HiveApi::class.java) }

    suspend fun loadHive(isAdmin: Boolean): Outcome<HiveSnapshot> =
        if (isAdmin) {
            when (val outcome = apiClient.outcome { api.live() }) {
                is Outcome.Ok -> {
                    val live = outcome.value
                    Outcome.Ok(
                        HiveSnapshot(
                            bees = live.bees,
                            counts = live.counts,
                            paused = live.paused,
                            now = live.now,
                            adminEndpoint = true,
                        ),
                    )
                }
                is Outcome.Err -> outcome
            }
        } else {
            when (val outcome = apiClient.outcome { api.bees() }) {
                is Outcome.Ok -> {
                    val bees = outcome.value.bees
                    Outcome.Ok(
                        HiveSnapshot(
                            bees = bees,
                            counts = HiveCounts(bees = bees.size),
                            paused = false,
                            now = null,
                            adminEndpoint = false,
                        ),
                    )
                }
                is Outcome.Err -> outcome
            }
        }

    suspend fun setPaused(paused: Boolean): Outcome<Boolean> =
        when (val outcome = apiClient.outcome { api.pause(PauseRequest(paused)) }) {
            is Outcome.Ok -> Outcome.Ok(outcome.value.paused)
            is Outcome.Err -> outcome
        }

    suspend fun getBee(id: String): Outcome<Bee> = apiClient.outcome { api.bee(id) }

    suspend fun getBeeRuns(
        id: String,
        before: Long? = null,
    ): Outcome<BeeRunsResponse> = apiClient.outcome { api.beeRuns(id = id, before = before) }

    suspend fun getBeeLife(id: String): Outcome<BeeLife> = apiClient.outcome { api.beeLife(id) }

    suspend fun getBeeHistory(id: String): Outcome<BeeHistoryResponse> = apiClient.outcome { api.beeHistory(id) }

    suspend fun getRun(id: Long): Outcome<RunDetail> = apiClient.outcome { api.run(id) }

    suspend fun getAutomationsForBee(beeId: String): Outcome<AutomationsResponse> = apiClient.outcome { api.automations(bee = beeId) }
}
