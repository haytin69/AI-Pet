package com.aipet.wear

import android.Manifest
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.Log
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.lifecycle.lifecycleScope
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.waitForUpOrCancellation
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import kotlinx.coroutines.Job
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.PlatformTextStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.wear.compose.material3.MaterialTheme
import androidx.wear.compose.material3.Text
import androidx.wear.tooling.preview.devices.WearDevices
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import com.aipet.wear.audio.AudioTrackPlayer
import com.aipet.wear.audio.MicCaptureService
import com.aipet.wear.audio.WavWriter
import com.aipet.wear.net.MdnsDiscovery
import com.aipet.wear.net.NetworkConfig
import com.aipet.wear.net.PetWebSocketClient
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * OPE-194/195/196/197: pet screen wired up to real push-to-talk mic capture,
 * mDNS server discovery, and a live WebSocket connection to the Mac server.
 *
 * Holding the Talk button starts [MicCaptureService] (foreground service,
 * so recording survives screen dimming / backgrounding on Wear OS) and
 * streams each captured PCM frame straight to [PetWebSocketClient] as it
 * arrives — no buffer-then-send. Releasing stops capture and sends an
 * explicit end-of-utterance signal (OPE-210 — see
 * [PetWebSocketClient.sendEndOfUtterance]; push-to-talk release stops
 * sending frames entirely, so the server's VAD can't detect silence on its
 * own to end-point). The socket stays open to receive the reply, which
 * plays live via [AudioTrackPlayer] (OPE-198).
 *
 * [MdnsDiscovery] runs at startup to resolve the Mac server's current LAN
 * address via `_aipet._tcp.local.` instead of relying on the hardcoded
 * fallback IP in [NetworkConfig] — see [startServerDiscovery].
 *
 * OPE-199: [PetUiState] is hoisted here (a plain [mutableStateOf], not
 * [PetScreen]'s local `remember`) and driven from the real pipeline events
 * below — [handlePressStart]/[handlePressEnd] for LISTENING/THINKING, the
 * first [onAudioChunk] of a reply for SPEAKING, and [onReplyComplete] for
 * back to IDLE — instead of the old tap-to-cycle placeholder. Rendered via
 * [PetAvatar] (OPE-205).
 */
class MainActivity : ComponentActivity(), PetWebSocketClient.Callback {

    private var micService: MicCaptureService? = null
    private var bound = false
    private val webSocketClient = PetWebSocketClient(this)
    private val replyAudio = ByteArrayOutputStream()

    // OPE-199: hoisted so it can be updated from callbacks that aren't
    // themselves @Composable (mic capture, WebSocket events) while still
    // being read reactively wherever it's consumed inside setContent —
    // Compose's snapshot state system supports writes from any thread.
    private val uiState = mutableStateOf(PetUiState.IDLE)

    // OPE-206: separate from uiState/PetUiState on purpose — connectivity
    // and "what the pet is doing" are orthogonal. Starts DISCONNECTED since
    // the very first connect() (kicked off from handlePressStart) hasn't
    // happened yet at app launch. reconnectAttempt is only meaningful while
    // status == RECONNECTING (shown in the UI as "Reconnecting… (N)").
    private val connectionStatus = mutableStateOf(ConnectionStatus.DISCONNECTED)
    private val reconnectAttempt = mutableStateOf(0)

    private lateinit var mdnsDiscovery: MdnsDiscovery
    private val discoveryHandler = Handler(Looper.getMainLooper())
    private var discoveryResolved = false

    // Server's TTS (Kokoro) sample rate — see pet_pipeline.py synthesize().
    private val replySampleRate = 24000
    private var audioPlayer: AudioTrackPlayer? = null

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, service: IBinder?) {
            val binder = service as MicCaptureService.LocalBinder
            micService = binder.getService()
            bound = true
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            micService = null
            bound = false
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // OPE-223: keep the display on and unlocked for as long as this
        // activity is in the foreground, instead of following the watch's
        // normal screen-timeout — this is a glanceable/ambient companion
        // face, not an app you tap through and put away. Only affects this
        // activity's window; the watch still sleeps normally once the app
        // is backgrounded/closed.
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        Intent(this, MicCaptureService::class.java).also { intent ->
            bindService(intent, connection, Context.BIND_AUTO_CREATE)
        }

        mdnsDiscovery = MdnsDiscovery(this)
        startServerDiscovery()

        setContent {
            AiPetTheme {
                PetScreen(
                    state = uiState.value,
                    connectionStatus = connectionStatus.value,
                    reconnectAttempt = reconnectAttempt.value,
                    onPressStart = ::handlePressStart,
                    onPressEnd = ::handlePressEnd,
                    hasMicPermission = { hasRecordAudioPermission() },
                    requestMicPermission = { requestPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO) },
                )
            }
        }
    }

    /**
     * OPE-197: resolve the Mac server's current address via mDNS at startup,
     * before the user ever presses Talk, so by the time they do the socket
     * connects to the right IP even if it's drifted since NetworkConfig's
     * hardcoded fallback was last updated.
     *
     * Discovery has no built-in timeout, so we enforce one here (4s): if
     * nothing resolves in that window, we stop discovery and proceed with
     * NetworkConfig's existing fallback value rather than leaving the app
     * stuck "discovering" forever — mDNS over WiFi can be flaky, and a
     * working-but-possibly-stale IP beats no connection at all.
     */
    private fun startServerDiscovery() {
        discoveryResolved = false
        mdnsDiscovery.discover(object : MdnsDiscovery.Listener {
            override fun onServiceResolved(host: String, port: Int) {
                discoveryResolved = true
                NetworkConfig.update(host, port)
                Log.d(TAG, "mDNS resolved server at $host:$port")
            }

            override fun onDiscoveryFailed(reason: String) {
                Log.w(TAG, "mDNS discovery failed to start: $reason — using fallback ${NetworkConfig.SERVER_HOST}:${NetworkConfig.SERVER_PORT}")
            }
        })
        discoveryHandler.postDelayed({
            if (!discoveryResolved) {
                Log.w(TAG, "mDNS discovery timed out — using fallback ${NetworkConfig.SERVER_HOST}:${NetworkConfig.SERVER_PORT}")
                mdnsDiscovery.stopDiscovery()
            }
        }, DISCOVERY_TIMEOUT_MS)
    }

    private val requestPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            Log.d(TAG, "RECORD_AUDIO granted")
        } else {
            Log.w(TAG, "RECORD_AUDIO denied — push-to-talk won't work")
        }
    }

    private fun hasRecordAudioPermission(): Boolean =
        ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED

    private var framesSent = 0
    private var framesDropped = 0
    // OPE-206: PetScreen's gesture handler always calls onPressEnd() on
    // release, even if onPressStart() bailed early (missing permission or
    // not connected) without actually starting capture. Tracks whether
    // capture is genuinely in flight so handlePressEnd() can no-op instead
    // of wrongly transitioning into THINKING / sending an end-of-utterance
    // signal for an utterance that never started.
    private var capturing = false

    private fun handlePressStart() {
        if (!hasRecordAudioPermission()) {
            requestPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
            return
        }

        // OPE-206: don't start capturing into a socket that isn't there —
        // previously this fell through and just silently dropped every PCM
        // frame (see the old comment on the sendPcm call below), which is
        // exactly the "hangs silently" behavior this ticket exists to fix.
        // A press while disconnected instead nudges an immediate reconnect
        // attempt (connect() bypasses any pending backoff delay) and bails;
        // connectionStatus already shows "Reconnecting…" so this isn't a
        // silent no-op from the user's perspective.
        if (!webSocketClient.isConnected) {
            webSocketClient.connect()
            return
        }

        // OPE-199: only once we know capture is actually going to start —
        // not before the permission/connection checks above, so neither a
        // denied permission nor a dead connection flashes the avatar into
        // LISTENING for a capture that never happens.
        uiState.value = PetUiState.LISTENING
        capturing = true

        framesSent = 0
        framesDropped = 0
        replyAudio.reset()

        // Barge-in: if the pet is still speaking from a previous turn, cut
        // it off now that the user wants to talk again.
        audioPlayer?.stop()
        audioPlayer = null

        // startForegroundService (not just startService) so the service can
        // legally call startForeground() even if the app is about to be
        // backgrounded — required by Wear OS/Android background restrictions.
        startForegroundService(Intent(this, MicCaptureService::class.java))
        micService?.setListener { chunk ->
            // Live streaming — one send() per ~20ms frame, no buffering. If
            // the socket isn't connected yet (still handshaking) the frame
            // is just dropped; short-lived, so losing a few ms at the very
            // start of an utterance is an acceptable tradeoff for simplicity
            // here versus queuing.
            if (webSocketClient.sendPcm(chunk)) framesSent++ else framesDropped++
        }
        micService?.startCapture()
    }

    private fun handlePressEnd() {
        if (!capturing) return
        capturing = false

        micService?.stopCapture()
        micService?.setListener(null)
        Log.d(TAG, "Stopped capture: $framesSent frames sent, $framesDropped dropped")
        // OPE-199: waiting on the server's reply now — no audio back yet.
        uiState.value = PetUiState.THINKING
        // OPE-210: explicit end-of-utterance signal. Capture just stopped
        // sending frames entirely (push-to-talk release), so the server's
        // VAD-based silence detection has nothing left to observe and would
        // otherwise wait forever — this empty frame tells it to process now.
        // Socket stays open to receive the reply.
        webSocketClient.sendEndOfUtterance()
    }

    // ---- PetWebSocketClient.Callback ----

    override fun onConnected() {
        Log.d(TAG, "WebSocket connected")
        connectionStatus.value = ConnectionStatus.CONNECTED
    }

    override fun onDisconnected(reason: String) {
        Log.d(TAG, "WebSocket disconnected: $reason")
        // OPE-206: usually immediately superseded by onReconnecting (the
        // client schedules a retry right after this callback) — set here
        // too as a defensive default in case a retry somehow doesn't get
        // scheduled, so the UI never gets stuck showing stale "Connected".
        connectionStatus.value = ConnectionStatus.DISCONNECTED
    }

    override fun onError(t: Throwable) {
        Log.e(TAG, "WebSocket error", t)
        connectionStatus.value = ConnectionStatus.DISCONNECTED
    }

    override fun onReconnecting(attempt: Int, delayMs: Long) {
        Log.d(TAG, "Reconnecting (attempt $attempt) in ${delayMs}ms")
        connectionStatus.value = ConnectionStatus.RECONNECTING
        reconnectAttempt.value = attempt
    }

    override fun onAudioChunk(bytes: ByteArray) {
        // Start playback on the very first chunk rather than waiting for the
        // whole reply — the point of OPE-198's streaming AudioTrack. This
        // `audioPlayer == null` check is also exactly "first chunk of this
        // reply", which is what OPE-199 uses to flip into SPEAKING.
        if (audioPlayer == null) {
            audioPlayer = AudioTrackPlayer(replySampleRate).also { it.start() }
            uiState.value = PetUiState.SPEAKING
        }
        audioPlayer?.write(bytes)

        // Also kept for verification via `adb pull` — cheap, and useful for
        // debugging without needing the watch's speaker.
        replyAudio.write(bytes)
    }

    override fun onReplyComplete() {
        // OPE-232: this callback fires the moment the server's end-of-reply
        // marker arrives over the socket — that's "no more bytes are
        // coming," not "the speaker has finished playing what it already
        // has." AudioTrack buffers internally, so there can still be up to
        // a couple seconds of queued audio left to physically play. Flipping
        // to IDLE right here (the old behavior) could either cut audio off
        // early or, worse, leave the SPEAKING animation stuck on-screen
        // *after* the audio has actually finished if this callback itself
        // gets delayed relative to playback — which is the exact "pet
        // stopped talking but animation still plays" bug this fixes.
        // Instead: keep the current SPEAKING state and screen-on as-is,
        // wait for AudioTrackPlayer to confirm the buffer has actually
        // drained, and only then flip to IDLE and tear the player down.
        val player = audioPlayer
        val pcm = replyAudio.toByteArray()
        replyAudio.reset()

        if (player == null) {
            // No audio ever started for this reply (server heard nothing) —
            // nothing to wait on.
            uiState.value = PetUiState.IDLE
        } else {
            lifecycleScope.launch {
                player.awaitDrained()
                // Only act if this is still the reply currently playing —
                // handlePressStart()'s barge-in may have already replaced
                // audioPlayer (and jumped uiState to LISTENING) while we
                // were waiting, in which case this drain-wait is stale and
                // must not stomp on the newer state.
                if (audioPlayer === player) {
                    uiState.value = PetUiState.IDLE
                    player.stop()
                    audioPlayer = null
                }
            }
        }

        if (pcm.isEmpty()) {
            Log.w(TAG, "Reply complete but no audio received (server may not have heard speech)")
            return
        }
        val outFile = File(getExternalFilesDir(null), "last_reply.wav")
        WavWriter.write(outFile, pcm, replySampleRate)
        val seconds = pcm.size / 2.0 / replySampleRate
        Log.d(TAG, "Reply complete: ${"%.2f".format(seconds)}s -> ${outFile.absolutePath}")
    }

    override fun onDestroy() {
        if (bound) {
            unbindService(connection)
            bound = false
        }
        audioPlayer?.stop()
        audioPlayer = null
        webSocketClient.close()
        mdnsDiscovery.stopDiscovery()
        discoveryHandler.removeCallbacksAndMessages(null)
        super.onDestroy()
    }

    companion object {
        private const val TAG = "MainActivity"
        private const val DISCOVERY_TIMEOUT_MS = 4000L
    }
}

enum class PetUiState {
    IDLE, LISTENING, THINKING, SPEAKING;

    fun label(): String = when (this) {
        IDLE -> "Idle"
        LISTENING -> "Listening…"
        THINKING -> "Thinking…"
        SPEAKING -> "Speaking…"
    }
}

/**
 * OPE-206: connectivity to server.py, orthogonal to [PetUiState] (what the
 * pet is currently doing). [DISCONNECTED] covers both "never connected yet"
 * (app just launched, user hasn't pressed Talk) and "a retry isn't
 * currently scheduled for some reason" — in normal operation a drop moves
 * straight to [RECONNECTING] since [PetWebSocketClient] auto-schedules a
 * retry on every unexpected disconnect.
 */
enum class ConnectionStatus {
    CONNECTED, RECONNECTING, DISCONNECTED;

    /** Null when there's nothing worth telling the user (fully connected). */
    fun label(attempt: Int): String? = when (this) {
        CONNECTED -> null
        RECONNECTING -> "Reconnecting… ($attempt)"
        DISCONNECTED -> "Not connected — press Talk to connect"
    }
}

@Composable
fun AiPetTheme(content: @Composable () -> Unit) {
    MaterialTheme(content = content)
}

// OPE-223 (round 5): round 4's vertical Column split made things worse in
// two ways the owner flagged after seeing it: (1) ContentScale.Crop on a
// wide rectangular top band cut real pieces off the square tiger source
// frames (ears, chin) to fill that non-square shape, which just looked
// broken — this is a circular watch face, and a wide short rectangle was
// never going to hold a square image without either cropping or
// letterboxing; and (2) the clock's own cell still had visible background
// around the (still too-small) text, i.e. the exact "black gap" complaint,
// just moved into a smaller box instead of solved. Reverted to a single
// fullscreen, uncropped (ContentScale.Fit, the same full circle used by
// the non-idle states) tiger with the clock overlaid directly on top of
// it near the bottom — since the tiger now genuinely covers the entire
// circular screen, there's no separate background left anywhere for a gap
// to appear in; the clock sits on the tiger, not next to it.
//
// OPE-231 (round 6 — owner spec, replacing the round 5 overlay above):
// stop treating "clock overlaid on the tiger" as the idle layout at all.
// When idle: the tiger recedes into the background and the clock is
// centered and sized as large as the screen can hold — the clock is now
// the primary idle content, the tiger a soft backdrop behind it, rather
// than two things competing for the same small strip of screen. The
// moment uiState leaves Idle, both revert instantly (clock gone, tiger
// back to full visibility) — re-keyed off `isIdle` exactly like round 5,
// just with different visuals. See IDLE_DIM_ALPHA / MaxSizePixelClock
// below.
//
// (Round 6.1, same day: owner asked for dim instead of blur — Modifier.blur
// only takes effect on API 31+ via RenderEffect and reads as a heavier,
// more expensive-looking effect than intended; a straight alpha dim is
// simpler, cheaper, and was the actual ask.)
private const val IDLE_DIM_ALPHA = 0.32f

// How long the dim/clock fade *in* when entering Idle (a soft settle
// feels right coming to rest). Leaving Idle is instant (0ms) per spec —
// "the moment the owner long-presses... the clock disappears immediately
// and the tiger [is] back to full brightness," since that's the transition
// that gates the mic actually starting to listen and any lag there reads
// as lag on the pet.
private const val IDLE_ENTER_TRANSITION_MS = 300

// OPE-223 (round 2): press-and-hold now requires holding past this
// threshold before the mic actually activates — a short tap no longer
// triggers listening. See the pointerInput block below for why.
private const val LONG_PRESS_THRESHOLD_MS = 450L

// OPE-237: how long a "peek" (a short tap while idle) shows the tiger at
// full brightness with the clock hidden before automatically settling back
// into the dimmed idle state — a quick glance at the pet without starting
// a conversation. Owner asked for "2-3 secs"; splitting the difference.
private const val PEEK_DURATION_MS = 2500L

@Composable
fun PetScreen(
    state: PetUiState = PetUiState.IDLE,
    connectionStatus: ConnectionStatus = ConnectionStatus.CONNECTED,
    reconnectAttempt: Int = 0,
    onPressStart: () -> Unit = {},
    onPressEnd: () -> Unit = {},
    hasMicPermission: () -> Boolean = { true },
    requestMicPermission: () -> Unit = {},
) {
    // OPE-223: face-only UI — no labels, no "Talk" button, no connection
    // status text. The avatar itself is the fullscreen touch target. A
    // small clock is the only text on screen, and it steps aside while the
    // face has your attention. Sizing/visibility below key off `state`
    // directly (see `isIdle`), not a separate "is the finger down right
    // now" flag — that way the face stays fullscreen and the clock stays
    // hidden for the whole LISTENING/THINKING/SPEAKING stretch, not just
    // the instant of the touch itself.
    val scope = rememberCoroutineScope()

    // OPE-237: purely local UI affordance — a short tap (below the
    // long-press threshold, so the mic never activates and PetUiState never
    // leaves Idle) briefly shows the tiger at full brightness with the
    // clock hidden, then settles back on its own. Deliberately not part of
    // PetUiState/MainActivity's hoisted state — the pipeline has no reason
    // to know about this, it's cosmetic only. peekJob is tracked so a
    // second tap during an active peek restarts the timer instead of
    // stacking two independent countdowns.
    var peeking by remember { mutableStateOf(false) }
    var peekJob by remember { mutableStateOf<Job?>(null) }

    // OPE-223: connection problems used to be a text line ("Reconnecting…
    // (2)") — now a non-text cue instead, dimming the face rather than
    // saying anything. Fully connected is full brightness (no visual
    // noise on the happy path); reconnecting dims partway; disconnected
    // dims further.
    val avatarAlpha by animateFloatAsState(
        targetValue = when (connectionStatus) {
            ConnectionStatus.CONNECTED -> 1f
            ConnectionStatus.RECONNECTING -> 0.55f
            ConnectionStatus.DISCONNECTED -> 0.3f
        },
        label = "avatarAlpha",
    )

    BoxWithConstraints(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            // NOTE: deliberately NOT a Button. Button's own built-in click
            // gesture handling competes with a pointerInput(detectTapGestures)
            // modifier attached to the same node — on real hardware this
            // caused the press to be swallowed by Button's internal gesture
            // detector before our onPress ever ran (nothing happened on
            // tap, no logs). A plain Box driven only by pointerInput has no
            // competing gesture detector, so the press/hold/release
            // sequence fires reliably.
            //
            // OPE-199: state itself is no longer set here — it's hoisted up
            // to MainActivity and driven by real pipeline events (see
            // uiState there); onPressStart/onPressEnd just trigger those
            // transitions indirectly by kicking off/ending capture.
            //
            // OPE-223 (round 2): plain detectTapGestures(onPress = ...)
            // used to start listening the instant a finger touched down,
            // so any touch — even one meant to just wake/glance at the
            // screen — fired the mic. Replaced with a manual
            // awaitEachGesture: a LONG_PRESS_THRESHOLD_MS timer is started
            // on down, and only calls onPressStart() if it fires before the
            // finger lifts. A short tap cancels the timer before it fires,
            // so nothing happens beyond the touch itself — which is enough
            // on its own to count as user activity and keep the screen from
            // dimming, on top of the FLAG_KEEP_SCREEN_ON already set for
            // the whole time this activity is in the foreground (see
            // MainActivity.onCreate) — a short tap doesn't need to *do*
            // anything extra for that.
            .pointerInput(Unit) {
                awaitEachGesture {
                    awaitFirstDown(requireUnconsumed = false)

                    if (!hasMicPermission()) {
                        requestMicPermission()
                        waitForUpOrCancellation()
                        return@awaitEachGesture
                    }

                    var micStarted = false
                    val longPressJob = scope.launch {
                        delay(LONG_PRESS_THRESHOLD_MS)
                        micStarted = true
                        onPressStart()
                    }

                    // Suspends until the pointer is released or the
                    // gesture is cancelled.
                    waitForUpOrCancellation()
                    longPressJob.cancel()

                    if (micStarted) {
                        onPressEnd()
                    } else {
                        // OPE-237: released before the long-press threshold
                        // — a genuine short tap, not an aborted long-press.
                        // Trigger the peek instead of doing nothing. Only
                        // meaningful while idle (peeking has no visible
                        // effect otherwise, since isIdle already gates
                        // dim/clock), but there's no reason to condition it
                        // on state here — harmless either way.
                        peekJob?.cancel()
                        peeking = true
                        peekJob = scope.launch {
                            delay(PEEK_DURATION_MS)
                            peeking = false
                        }
                    }
                }
            },
        contentAlignment = Alignment.Center,
    ) {
        // Use the smaller of width/height so this is correct on both round
        // and square watch faces (round screens report maxWidth == maxHeight
        // anyway, but this is the safe general case).
        val screenSize = minOf(maxWidth, maxHeight)

        // OPE-223/OPE-231: tied to the actual pipeline state, not just
        // whether the screen is currently being touched — re-keyed off
        // `isIdle` rather than a separate touch-tracking flag, so blur/clock
        // stay off through the whole LISTENING/THINKING/SPEAKING stretch,
        // not just the instant of the press itself, and only come back once
        // uiState returns to Idle (i.e. after Speaking finishes).
        val isIdle = state == PetUiState.IDLE

        // OPE-237: dim/clock should also stand down during a peek, exactly
        // as if idle had ended — folded into the same isIdle-driven checks
        // below rather than a parallel code path, so "idle and settled" is
        // the only condition that ever shows the dim+clock combo.
        val showIdleFace = isIdle && !peeking

        // OPE-231 (round 6.1): dimmed (not blurred) while idle, full
        // brightness everywhere else. Entering Idle eases in over
        // IDLE_ENTER_TRANSITION_MS; leaving is instant (snap) per spec —
        // the tiger must be back to full visibility the moment the owner
        // starts a long-press (or taps to peek), not after a fade.
        val idleDimAlpha by animateFloatAsState(
            targetValue = if (showIdleFace) IDLE_DIM_ALPHA else 1f,
            animationSpec = if (showIdleFace) tween(IDLE_ENTER_TRANSITION_MS) else snap(),
            label = "idleDimAlpha",
        )

        // OPE-223 (round 5): same fullscreen, uncropped tiger in both
        // states — the circular watch face is round, the source frames are
        // square; Fit (the default) is what actually shows the *whole*
        // tiger inside that circle without cutting anything off.
        //
        // avatarAlpha (connection status) and idleDimAlpha (idle dimming)
        // multiply together rather than fighting over one alpha value —
        // e.g. idle *and* reconnecting dims further than either alone,
        // which is the correct combined signal.
        PetAvatar(
            state = state,
            modifier = Modifier
                .size(screenSize)
                .alpha(avatarAlpha * idleDimAlpha),
            // OPE-237: keep the idle animation actually playing during a
            // peek — a peek is a full-brightness moment despite `state`
            // still being IDLE, so the OPE-228 idle-freeze shouldn't apply.
            forceAnimate = peeking,
        )

        // OPE-231/OPE-237: clock is no longer boxed into a strip of the
        // tiger — it's the primary idle content, centered and sized as
        // large as the circular screen can hold, and now also hides during
        // a peek (showIdleFace), not just when uiState leaves Idle.
        // AnimatedVisibility's exit is an instant fadeOut(snap-equivalent
        // 0ms) so it disappears the moment Idle ends *or* a peek starts,
        // matching the tiger's instant return to full brightness above; the
        // enter fade softens the settle back into the dimmed idle face.
        AnimatedVisibility(
            visible = showIdleFace,
            enter = fadeIn(tween(IDLE_ENTER_TRANSITION_MS)),
            exit = fadeOut(snap()),
        ) {
            MaxSizePixelClock(screenSize = screenSize)
        }
    }
}

// OPE-223: references res/font/pixel_art.ttf — the owner-supplied pixel
// font, dropped in at that exact path/filename (Android resource names must
// be lowercase snake_case, which "pixel_art" already is). This is a build-
// time resource reference, not a runtime lookup: until pixel_art.ttf
// actually exists at that path, R.font.pixel_art won't resolve and the
// module won't compile. If you need to build/preview before the font file
// is in place, swap this out for FontFamily.Default temporarily.
private val PixelFontFamily = FontFamily(Font(R.font.pixel_art))

// OPE-223 (round 2): the tiger's dominant fur color is a deep orange
// (~#F9870A, sampled from pet_idle_01.png — see the old comment history on
// this constant). Using that same orange for the clock made it blend into
// the tiger instead of standing apart from it, especially since the two
// sit close together on screen. Switched to a cool light blue — orange's
// complement on the color wheel, and cool colors read clearly against both
// a warm orange face and Wear Material3's near-black background.
private val PixelClockColor = Color(0xFF4FC3F7)

// OPE-231: "sized as large as the screen can hold" needs to be robust to
// whatever the pixel font's actual glyph metrics turn out to be — guessing
// another screen-relative fraction is exactly the pattern that took three
// rounds (OPE-223 rounds 2/3/5) to get wrong in different ways once seen
// on-device. Instead, measure the real text at a shrinking sequence of
// candidate font sizes and stop at the first that fits inside the largest
// axis-aligned square inscribed in the circular screen (screenSize / √2)
// — the one bound that's geometrically guaranteed not to clip against the
// circular bezel regardless of this specific font's width/height quirks,
// the same "make it structurally impossible to get wrong" approach that
// fixed the tiger/clock overlap in round 3.
private const val CLOCK_MAX_FONT_FRACTION = 0.9f // starting candidate, as a fraction of screen size
private const val CLOCK_SHRINK_STEP = 0.92f
private const val CLOCK_MIN_FONT_SP = 8f
private const val INSCRIBED_SQUARE_FACTOR = 0.7071f // 1/sqrt(2)

@Composable
private fun MaxSizePixelClock(screenSize: Dp, modifier: Modifier = Modifier) {
    var now by remember { mutableStateOf(currentTimeString()) }

    LaunchedEffect(Unit) {
        while (true) {
            now = currentTimeString()
            delay(1000L)
        }
    }

    val textMeasurer = rememberTextMeasurer()
    val density = LocalDensity.current
    var fontSizeSp by remember(screenSize) { mutableFloatStateOf(screenSize.value * CLOCK_MAX_FONT_FRACTION) }

    val baseStyle = TextStyle(
        fontFamily = PixelFontFamily,
        color = PixelClockColor,
        platformStyle = PlatformTextStyle(includeFontPadding = false),
    )

    // Keyed on digit count (now.length), not the exact time string — the
    // pixel font's per-glyph width doesn't change between e.g. "9:41" and
    // "9:42", only between "9:41" and "10:41", so there's no need to
    // re-measure every single second-tick.
    LaunchedEffect(screenSize, now.length) {
        val maxBoxPx = with(density) { screenSize.toPx() * INSCRIBED_SQUARE_FACTOR }
        var candidate = screenSize.value * CLOCK_MAX_FONT_FRACTION
        while (candidate > CLOCK_MIN_FONT_SP) {
            val measured = textMeasurer.measure(
                text = now,
                style = baseStyle.copy(fontSize = candidate.sp, lineHeight = candidate.sp),
            )
            if (measured.size.width <= maxBoxPx && measured.size.height <= maxBoxPx) break
            candidate *= CLOCK_SHRINK_STEP
        }
        fontSizeSp = candidate
    }

    Text(
        text = now,
        modifier = modifier,
        style = baseStyle.copy(fontSize = fontSizeSp.sp, lineHeight = fontSizeSp.sp),
    )
}

// OPE-223: 12-hour clock (1-12), no leading zero, no AM/PM marker — kept
// deliberately compact for the pixel font at this size. Swap to "h:mm a"
// if AM/PM disambiguation turns out to matter in practice.
private fun currentTimeString(): String =
    SimpleDateFormat("h:mm", Locale.getDefault()).format(Date())

@Preview(device = WearDevices.SMALL_ROUND, showSystemUi = true)
@Composable
fun PetScreenPreview() {
    AiPetTheme {
        PetScreen()
    }
}
