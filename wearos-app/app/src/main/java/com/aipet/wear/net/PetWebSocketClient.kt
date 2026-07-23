package com.aipet.wear.net

import android.os.Handler
import android.os.Looper
import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import java.util.concurrent.TimeUnit
import kotlin.math.min

/**
 * OPE-196: persistent WebSocket connection to server.py's `/ws/audio`
 * endpoint. Streams PCM16 frames out as they're captured (no buffering —
 * [sendPcm] is called once per ~20ms frame from [MicCaptureService]'s
 * listener) and delivers reply audio frames back via [Callback.onAudioChunk],
 * with an empty binary frame from the server signalling end-of-reply
 * ([Callback.onReplyComplete]), matching server.py's protocol.
 *
 * OPE-206: auto-reconnects with exponential backoff (capped) on any
 * unexpected disconnect (WiFi drop, Mac asleep/unreachable, ping-timeout —
 * see OPE-221's on-device ping-timeout disconnects, which this now recovers
 * from automatically instead of leaving the app silently dead until the
 * user notices and force-quits/reopens it). [Callback.onReconnecting] fires
 * before each retry so the UI can show a clear "reconnecting" state rather
 * than just hanging. A deliberate [close] (e.g. `onDestroy`) is tracked
 * separately so it does *not* trigger a reconnect attempt.
 */
class PetWebSocketClient(private val callback: Callback) {

    interface Callback {
        fun onConnected()
        fun onDisconnected(reason: String)
        fun onError(t: Throwable)
        /** OPE-206: about to retry the connection after [delayMs] (already elapsing when this fires). */
        fun onReconnecting(attempt: Int, delayMs: Long)
        fun onAudioChunk(bytes: ByteArray)
        fun onReplyComplete()
    }

    companion object {
        private const val TAG = "PetWebSocketClient"
        private const val INITIAL_BACKOFF_MS = 1000L
        private const val MAX_BACKOFF_MS = 30000L
        // 2^5 * 1000ms = 32000ms already exceeds MAX_BACKOFF_MS, so there's
        // no point letting the exponent (and the bit-shift computing it)
        // grow past this — delay is clamped by MAX_BACKOFF_MS regardless,
        // this just keeps the shift itself small for a long-running app
        // that might rack up many, many retries over hours/days.
        private const val MAX_BACKOFF_EXPONENT = 5
    }

    // No read timeout: this is a long-lived streaming connection, not a
    // request/response call, so OkHttp's default timeouts would kill it.
    private val client = OkHttpClient.Builder()
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    private var webSocket: WebSocket? = null
    private val mainHandler = Handler(Looper.getMainLooper())
    private var reconnectRunnable: Runnable? = null
    private var reconnectAttempt = 0
    // Set by close(); suppresses auto-reconnect so a deliberate shutdown
    // (e.g. onDestroy) doesn't immediately try to reopen the socket.
    private var manuallyClosed = false

    val isConnected: Boolean
        get() = webSocket != null

    /** True while waiting on the backoff timer for a scheduled retry. */
    val isReconnectPending: Boolean
        get() = reconnectRunnable != null

    fun connect() {
        if (webSocket != null) return
        manuallyClosed = false
        // A manual connect() (e.g. the user pressing Talk again) should try
        // right now rather than wait out whatever backoff delay is still
        // pending from a previous failure.
        cancelPendingReconnect()
        openSocket()
    }

    private fun openSocket() {
        val request = Request.Builder().url(NetworkConfig.WS_URL).build()
        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                Log.d(TAG, "Connected to ${NetworkConfig.WS_URL}")
                reconnectAttempt = 0
                callback.onConnected()
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                if (bytes.size == 0) {
                    callback.onReplyComplete()
                } else {
                    callback.onAudioChunk(bytes.toByteArray())
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.e(TAG, "WebSocket failure", t)
                this@PetWebSocketClient.webSocket = null
                callback.onError(t)
                scheduleReconnect()
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                Log.d(TAG, "WebSocket closed: $code $reason")
                this@PetWebSocketClient.webSocket = null
                callback.onDisconnected(reason)
                scheduleReconnect()
            }
        })
    }

    /**
     * OPE-206: schedules a retry after an exponential-backoff delay
     * (1s, 2s, 4s, 8s, 16s, 30s, 30s, ...), unless the disconnect was from
     * a deliberate [close] — a torn-down app shouldn't reopen a socket a
     * moment later.
     */
    private fun scheduleReconnect() {
        if (manuallyClosed) return

        val exponent = min(reconnectAttempt, MAX_BACKOFF_EXPONENT)
        val delayMs = min(INITIAL_BACKOFF_MS * (1L shl exponent), MAX_BACKOFF_MS)
        reconnectAttempt++

        callback.onReconnecting(reconnectAttempt, delayMs)

        val runnable = Runnable {
            reconnectRunnable = null
            openSocket()
        }
        reconnectRunnable = runnable
        mainHandler.postDelayed(runnable, delayMs)
    }

    private fun cancelPendingReconnect() {
        reconnectRunnable?.let { mainHandler.removeCallbacks(it) }
        reconnectRunnable = null
    }

    /** Sends one PCM16 frame. Returns false if not currently connected (caller should drop the frame). */
    fun sendPcm(chunk: ByteArray): Boolean {
        val ws = webSocket ?: return false
        return ws.send(chunk.toByteString(0, chunk.size))
    }

    /**
     * OPE-210: signals the server that the current utterance is finished —
     * an explicit empty binary frame, mirroring the empty-frame-as-marker
     * convention server.py already uses in the other direction (empty frame
     * = end-of-reply, see [onMessage] above).
     *
     * Needed because push-to-talk release ([MicCaptureService.stopCapture])
     * stops sending frames entirely — no more audio at all, not even
     * silence — so the server's VAD-based silence detection would otherwise
     * never fire on its own (there's nothing left arriving for it to
     * classify as silence). Before this, releasing the Talk button just
     * left the server blocked forever waiting for bytes that would never
     * come, so no reply was ever sent. Call this right after
     * [MicCaptureService.stopCapture] on every release.
     */
    fun sendEndOfUtterance(): Boolean {
        val ws = webSocket
        if (ws == null) {
            Log.w(TAG, "sendEndOfUtterance: no active WebSocket — nothing sent")
            return false
        }
        val ok = ws.send(ByteString.EMPTY)
        Log.d(TAG, "sendEndOfUtterance: sent=$ok")
        return ok
    }

    fun close() {
        manuallyClosed = true
        cancelPendingReconnect()
        webSocket?.close(1000, "client closing")
        webSocket = null
    }
}
