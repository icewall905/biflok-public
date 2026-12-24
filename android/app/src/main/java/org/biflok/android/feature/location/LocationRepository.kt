package org.biflok.android.feature.location

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.first
import org.biflok.android.core.AppContainer
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome

interface LocationDataSource {
    suspend fun load(): Outcome<LocationStateDto>

    suspend fun saveSettings(settings: LocationSettingsDto): Outcome<LocationStateDto>

    suspend fun report(report: LocationReportRequest): Outcome<LocationReportResponse>

    suspend fun find(): Outcome<FindDto>
}

/**
 * The signed-in person's location routes. The server always acts for the account's own person;
 * this repository has no way to name anybody else.
 */
class LocationRepository(
    private val clientFor: suspend () -> ApiClient,
) : LocationDataSource {
    constructor(apiClient: ApiClient) : this({ apiClient })

    override suspend fun load(): Outcome<LocationStateDto> = call { it.location() }

    override suspend fun saveSettings(settings: LocationSettingsDto): Outcome<LocationStateDto> =
        call { it.putSettings(settings.toRequest()) }

    override suspend fun report(report: LocationReportRequest): Outcome<LocationReportResponse> = call { it.report(report) }

    override suspend fun find(): Outcome<FindDto> = call { it.find() }

    private suspend fun <T> call(block: suspend (LocationApi) -> T): Outcome<T> {
        val client =
            try {
                clientFor()
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                return Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
            }
        return client.outcome { block(client.create(LocationApi::class.java)) }
    }

    companion object {
        fun fromContainer(container: AppContainer): LocationRepository =
            LocationRepository {
                container.apiClientFor(container.appSettings.serverUrl.first())
            }
    }
}

/** Turns sharing off on the server, keeping the other switches as they are. */
suspend fun LocationDataSource.turnSharingOff(): Outcome<LocationStateDto> =
    when (val current = load()) {
        is Outcome.Ok -> saveSettings(current.value.settings.copy(sharing = false))
        is Outcome.Err -> current
    }
