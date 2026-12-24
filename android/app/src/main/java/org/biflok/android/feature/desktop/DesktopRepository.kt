package org.biflok.android.feature.desktop

import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome
import retrofit2.http.GET

interface DesktopApi {
    /** Live Desktop Bee sessions visible to this account (02 §A visibility rules). */
    @GET("desktop/live")
    suspend fun live(): LiveSessions
}

class DesktopRepository(
    private val apiClient: ApiClient,
) {
    private val api: DesktopApi = apiClient.create(DesktopApi::class.java)

    suspend fun live(): Outcome<List<SessionItem>> = apiClient.outcome { api.live().items }
}
