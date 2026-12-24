package org.biflok.android.core.net

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.serialization.json.Json
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.logging.HttpLoggingInterceptor
import org.biflok.android.BuildConfig
import org.biflok.android.core.json.BiflokJson
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import java.io.IOException

class SessionEvents {
    private val _expired = MutableSharedFlow<Unit>(extraBufferCapacity = 1)
    val expired: SharedFlow<Unit> = _expired.asSharedFlow()

    internal fun notifyExpired() {
        _expired.tryEmit(Unit)
    }
}

/** Reads retry once after 400 ms on a connection drop. Writes are never retried. */
class ReadRetryInterceptor(
    private val delayMillis: Long = DEFAULT_RETRY_DELAY_MILLIS,
    private val sleeper: (Long) -> Unit = { Thread.sleep(it) },
) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        return try {
            chain.proceed(request)
        } catch (error: IOException) {
            if (!isRead(request) || Thread.currentThread().isInterrupted) throw error
            sleeper(delayMillis)
            chain.proceed(request)
        }
    }

    private fun isRead(request: Request): Boolean = request.method == "GET"

    companion object {
        const val DEFAULT_RETRY_DELAY_MILLIS = 400L
    }
}

class ApiClient(
    serverUrl: String = DEFAULT_SERVER_URL,
    cookieJar: CookieJar,
    private val sessionEvents: SessionEvents = SessionEvents(),
    enableLogging: Boolean = BuildConfig.DEBUG,
    loggingLogger: HttpLoggingInterceptor.Logger? = null,
    retryDelayMillis: Long = ReadRetryInterceptor.DEFAULT_RETRY_DELAY_MILLIS,
    private val json: Json = BiflokJson,
) {
    val apiBaseUrl: HttpUrl = apiBaseUrl(serverUrl)

    val sessionExpired: SharedFlow<Unit> = sessionEvents.expired

    val okHttpClient: OkHttpClient =
        OkHttpClient
            .Builder()
            .cookieJar(cookieJar)
            // No silent replay of writes by OkHttp; ReadRetryInterceptor handles reads explicitly.
            .retryOnConnectionFailure(false)
            .addInterceptor(sessionExpiredInterceptor(cookieJar))
            .addInterceptor(ReadRetryInterceptor(retryDelayMillis))
            .apply {
                if (enableLogging) {
                    val interceptor =
                        (
                            if (loggingLogger != null) {
                                HttpLoggingInterceptor(loggingLogger)
                            } else {
                                HttpLoggingInterceptor()
                            }
                        ).apply {
                            level = HttpLoggingInterceptor.Level.HEADERS
                            redactHeader("Cookie")
                            redactHeader("Set-Cookie")
                            redactHeader("Authorization")
                        }
                    addInterceptor(interceptor)
                }
            }.build()

    val retrofit: Retrofit =
        Retrofit
            .Builder()
            .baseUrl(apiBaseUrl)
            .client(okHttpClient)
            .addConverterFactory(json.asConverterFactory(JSON_MEDIA_TYPE))
            .build()

    fun <T> create(service: Class<T>): T = retrofit.create(service)

    fun apiUrl(path: String): HttpUrl =
        apiBaseUrl.resolve(path.removePrefix("/"))
            ?: error("Cannot resolve API path: $path")

    /** Runs a Retrofit call and maps HTTP and network failures to [Outcome]. */
    suspend fun <T> outcome(block: suspend () -> T): Outcome<T> =
        try {
            Outcome.Ok(block())
        } catch (error: CancellationException) {
            throw error
        } catch (error: HttpException) {
            val body = runCatching { error.response()?.errorBody()?.string() }.getOrNull()
            Outcome.Err(ApiError.fromHttp(error.code(), body))
        } catch (_: IOException) {
            Outcome.Err(ApiError.Offline)
        } catch (error: Exception) {
            Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
        }

    private fun sessionExpiredInterceptor(cookieJar: CookieJar): Interceptor =
        Interceptor { chain ->
            val response = chain.proceed(chain.request())
            if (response.code == 401) {
                if (cookieJar is SessionCookieJar) {
                    cookieJar.clear()
                }
                sessionEvents.notifyExpired()
            }
            response
        }

    companion object {
        const val DEFAULT_SERVER_URL = "https://biflok.example"
        private const val API_PREFIX = "/admin/api/"
        private val JSON_MEDIA_TYPE = "application/json".toMediaType()

        fun apiBaseUrl(serverUrl: String): HttpUrl {
            val trimmed = serverUrl.trim().trimEnd('/')
            val normalized =
                when {
                    trimmed.endsWith("/admin/api") -> "$trimmed/"
                    else -> "$trimmed$API_PREFIX"
                }
            return normalized.toHttpUrlOrNull()
                ?: error("Invalid server URL: $serverUrl")
        }
    }
}
