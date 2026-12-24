package org.biflok.android.core.net

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.channelFlow
import okhttp3.HttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.sse.EventSource
import okhttp3.sse.EventSourceListener
import okhttp3.sse.EventSources

data class SseEvent(
    val id: String?,
    val event: String?,
    val data: String,
)

object Sse {
    fun flow(
        client: OkHttpClient,
        url: HttpUrl,
        headers: Map<String, String> = emptyMap(),
        lastEventId: String? = null,
        reconnectDelayMillis: Long = 1_000L,
    ): Flow<SseEvent> =
        channelFlow {
            val factory = EventSources.createFactory(client)
            var lastId = lastEventId

            fun buildRequest(): Request {
                val builder = Request.Builder().url(url).header("Accept", "text/event-stream")
                headers.forEach { (name, value) -> builder.header(name, value) }
                lastId?.let { builder.header("Last-Event-ID", it) }
                return builder.build()
            }

            try {
                while (true) {
                    val finished = CompletableDeferred<Unit>()
                    val listener =
                        object : EventSourceListener() {
                            override fun onEvent(
                                eventSource: EventSource,
                                id: String?,
                                type: String?,
                                data: String,
                            ) {
                                if (!id.isNullOrEmpty()) lastId = id
                                trySend(SseEvent(id = id, event = type, data = data))
                            }

                            override fun onClosed(eventSource: EventSource) {
                                finished.complete(Unit)
                            }

                            override fun onFailure(
                                eventSource: EventSource,
                                t: Throwable?,
                                response: Response?,
                            ) {
                                finished.complete(Unit)
                            }
                        }
                    val eventSource = factory.newEventSource(buildRequest(), listener)
                    try {
                        finished.await()
                    } finally {
                        eventSource.cancel()
                    }
                    delay(reconnectDelayMillis)
                }
            } catch (error: CancellationException) {
                throw error
            }
        }
}
