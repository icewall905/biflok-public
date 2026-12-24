package org.biflok.android.feature.turns

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.ui.StatePillTone
import retrofit2.HttpException
import retrofit2.Response
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.PUT
import retrofit2.http.Path
import retrofit2.http.Query
import java.util.Locale
import java.util.concurrent.TimeUnit

/** Where a turn came from; the server leaves out what it does not know. */
@Serializable
data class TurnOrigin(
    val area: String? = null,
    val satellite: String? = null,
    val person: String? = null,
)

/** One row of `GET /admin/api/traces`. `input` and `output` are null when the text was not kept. */
@Serializable
data class TurnDto(
    val id: Long,
    @SerialName("created_at") val createdAt: String,
    val source: String = "",
    val outcome: String = "",
    @SerialName("duration_ms") val durationMs: Double? = null,
    val silent: Boolean? = null,
    val input: String? = null,
    val output: String? = null,
    val origin: TurnOrigin? = null,
    val followup: TurnFollowup? = null,
    val label: String? = null,
)

/** A turn someone marked for a later look. */
@Serializable
data class TurnFollowup(
    val comment: String? = null,
    @SerialName("created_by") val createdBy: String = "",
    @SerialName("created_at") val createdAt: String = "",
)

/** One row of `GET /admin/api/followups`: a marked turn with the mark's fields beside its own. */
@Serializable
data class MarkedTurnDto(
    val id: Long,
    @SerialName("created_at") val createdAt: String,
    val source: String = "",
    val outcome: String = "",
    @SerialName("duration_ms") val durationMs: Double? = null,
    val comment: String? = null,
    @SerialName("marked_by") val markedBy: String = "",
    @SerialName("marked_at") val markedAt: String = "",
    val input: String? = null,
    val output: String? = null,
) {
    fun asTurn() =
        TurnDto(
            id = id,
            createdAt = createdAt,
            source = source,
            outcome = outcome,
            durationMs = durationMs,
            input = input,
            output = output,
            followup = TurnFollowup(comment = comment, createdBy = markedBy, createdAt = markedAt),
        )
}

/** The console's turn list (server/biflok/admin.py); the server answers 403 to non-admins. */
interface TurnsApi {
    @GET("traces")
    suspend fun turns(
        @Query("limit") limit: Int,
        @Query("before") before: Long? = null,
        @Query("source") source: String? = null,
        @Query("search") search: String? = null,
        @Query("scope") scope: String? = null,
    ): List<TurnDto>

    @GET("followups")
    suspend fun marked(
        @Query("limit") limit: Int,
    ): List<MarkedTurnDto>

    @GET("traces/{id}")
    suspend fun turn(
        @Path("id") id: Long,
    ): TurnDetailDto

    @PUT("traces/{id}/followup")
    suspend fun mark(
        @Path("id") id: Long,
        @Body body: FollowupRequest,
    ): TurnFollowup

    @DELETE("traces/{id}/followup")
    suspend fun unmark(
        @Path("id") id: Long,
    ): Response<Unit>

    @PUT("turns/{id}/label")
    suspend fun label(
        @Path("id") id: Long,
        @Body body: LabelRequest,
    ): LabelResponse

    @POST("traces/{id}/explain")
    suspend fun explain(
        @Path("id") id: Long,
    ): TurnExplanation
}

class TurnsRepository(
    private val apiClient: ApiClient,
) {
    private val api: TurnsApi by lazy { apiClient.create(TurnsApi::class.java) }

    /** The model may take 20 s to explain a turn, longer than the client waits for an ordinary answer. */
    private val slowApi: TurnsApi by lazy {
        apiClient.retrofit
            .newBuilder()
            .client(
                apiClient.okHttpClient
                    .newBuilder()
                    .readTimeout(EXPLAIN_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                    .build(),
            ).build()
            .create(TurnsApi::class.java)
    }

    suspend fun load(
        source: String?,
        before: Long? = null,
        search: String = "",
        scope: TurnSearchScope = TurnSearchScope.Input,
    ): Outcome<List<TurnDto>> =
        apiClient.outcome {
            val term = search.ifEmpty { null }
            api.turns(
                limit = PAGE_SIZE,
                before = before,
                source = source,
                search = term,
                scope = term?.let { scope.param },
            )
        }

    /** The latest marks, most recently marked first. The server pages and searches only the full list. */
    suspend fun marked(): Outcome<List<TurnDto>> = apiClient.outcome { api.marked(MARKED_LIMIT).map(MarkedTurnDto::asTurn) }

    suspend fun turn(id: Long): Outcome<TurnDetailDto> = apiClient.outcome { api.turn(id) }

    suspend fun mark(
        id: Long,
        comment: String,
    ): Outcome<TurnFollowup> = apiClient.outcome { api.mark(id, FollowupRequest(comment.trim().ifEmpty { null })) }

    suspend fun unmark(id: Long): Outcome<Unit> =
        apiClient.outcome {
            val response = api.unmark(id)
            if (!response.isSuccessful) throw HttpException(response)
        }

    suspend fun label(
        id: Long,
        label: TurnLabel,
    ): Outcome<LabelResponse> = apiClient.outcome { api.label(id, LabelRequest(label.param)) }

    suspend fun explain(id: Long): Outcome<TurnExplanation> = apiClient.outcome { slowApi.explain(id) }

    companion object {
        const val PAGE_SIZE = 25
        private const val MARKED_LIMIT = 100
        private const val EXPLAIN_TIMEOUT_SECONDS = 60L
    }
}

/** The filter chips; `source` is the server's name for where a turn came in. */
enum class TurnFilter(
    val label: String,
    val source: String?,
) {
    All("All", null),
    Marked("Marked", null),
    Streaming("Streaming", "stream"),
    Desktop("Desktop", "desktop"),
    Matrix("Matrix", "matrix"),
    Api("API", "api"),
    Tasks("Standing tasks", "agent"),
}

/** Which text a search looks in. */
enum class TurnSearchScope(
    val label: String,
    val param: String,
) {
    Input("In what was said", "input"),
    Output("In the reply", "output"),
}

internal fun words(value: String): String = value.replace('_', ' ').replaceFirstChar { it.titlecase(Locale.ROOT) }

/** The same names the console uses. */
fun turnSourceLabel(source: String): String =
    when (source) {
        "stream" -> "Streaming turn"
        "background" -> "Background reply"
        "agent" -> "Standing task"
        "api" -> "API turn"
        else -> words(source)
    }

data class TurnStatus(
    val label: String,
    val tone: StatePillTone,
)

/** What deserves a pill: a turn that did not complete, or one that kept quiet; otherwise none. */
fun turnStatus(turn: TurnDto): TurnStatus? = turnStatus(turn.outcome, turn.silent)

fun turnStatus(
    outcome: String,
    silent: Boolean?,
): TurnStatus? =
    when {
        outcome == "cancelled" -> TurnStatus("Cancelled", StatePillTone.Neutral)
        outcome == "step_cap" -> TurnStatus("Ran out of steps", StatePillTone.Failed)
        outcome == "budget" -> TurnStatus("Ran out of time", StatePillTone.Failed)
        outcome != "ok" -> TurnStatus(words(outcome), StatePillTone.Failed)
        silent == true -> TurnStatus("Silent", StatePillTone.Neutral)
        else -> null
    }

/** "Office · Hugo · 2.4 s": the room, the person and how long it took, as far as known. */
fun turnFacts(turn: TurnDto): String {
    val room =
        turn.origin?.area
            ?: turn.origin
                ?.satellite
                ?.removePrefix("assist_satellite.")
                ?.removeSuffix("_assist_satellite")
    val took = turn.durationMs?.let { String.format(Locale.ROOT, "%.1f s", it / 1000) }
    val label = TurnLabel.of(turn.label)?.words
    return listOfNotNull(room?.let(::words), turn.origin?.person?.let(::words), took, label).joinToString(" · ")
}
