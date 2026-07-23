package com.aipet.wear

import androidx.compose.foundation.Image
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import kotlinx.coroutines.delay

/**
 * OPE-199/OPE-205: Pip's avatar — a hand-drawn tiger face, animated as a
 * looping PNG frame sequence per [PetUiState]. See
 * `wearos-app/AVATAR_SPEC.md` for the full asset spec (frame counts, fps,
 * naming convention, and the image-gen prompts the frames were made from).
 *
 * Each state's frame list loops continuously for as long as that state
 * stays current — there's no fixed-length "play once" animation, since we
 * don't know in advance how long listening/thinking/speaking will last.
 * [LaunchedEffect] keyed on [state] means Compose automatically cancels the
 * previous state's ticker and starts a fresh one at frame 0 the moment
 * [state] changes, rather than picking up wherever the old loop left off.
 *
 * Frame counts aren't required to match across states — e.g. idle currently
 * ships 3 hand-drawn frames while the others ship 4; the loop just wraps
 * on whatever `frames[state]!!.size` actually is.
 */
private val FRAMES: Map<PetUiState, List<Int>> = mapOf(
    PetUiState.IDLE to listOf(
        R.drawable.pet_idle_01,
        R.drawable.pet_idle_02,
        R.drawable.pet_idle_03,
    ),
    PetUiState.LISTENING to listOf(
        R.drawable.pet_listening_01,
        R.drawable.pet_listening_02,
        R.drawable.pet_listening_03,
        R.drawable.pet_listening_04,
    ),
    PetUiState.THINKING to listOf(
        R.drawable.pet_thinking_01,
        R.drawable.pet_thinking_02,
        R.drawable.pet_thinking_03,
        R.drawable.pet_thinking_04,
    ),
    PetUiState.SPEAKING to listOf(
        R.drawable.pet_speaking_01,
        R.drawable.pet_speaking_02,
        R.drawable.pet_speaking_03,
        R.drawable.pet_speaking_04,
    ),
)

// Playback rate per state — see AVATAR_SPEC.md's "Frame sequences" table
// for the reasoning behind each (slower/dreamier for thinking, snappier for
// speaking, etc). These are the *nominal* rates; ANIMATION_SLOWDOWN below
// stretches every state's actual frame duration uniformly on top of these,
// so the relative feel between states (thinking still dreamier than
// speaking) is unchanged — just all scaled down together.
private val FPS: Map<PetUiState, Int> = mapOf(
    PetUiState.IDLE to 8,
    PetUiState.LISTENING to 10,
    PetUiState.THINKING to 6,
    PetUiState.SPEAKING to 12,
)

// Owner asked to slow all animations down by 40% — each frame stays on
// screen 40% longer (1.4x the nominal duration from FPS above) rather than
// changing the FPS table itself, so this one knob covers every state.
private const val ANIMATION_SLOWDOWN = 1.4f

// OPE-223 (round 3): idle specifically asked to be even slower than that —
// layered on top of ANIMATION_SLOWDOWN rather than replacing it, so idle
// ends up at 1.4 * 1.6 = 2.24x its nominal duration while
// listening/thinking/speaking stay at the blanket 1.4x from before.
private const val IDLE_EXTRA_SLOWDOWN = 1.6f

@Composable
fun PetAvatar(
    state: PetUiState,
    modifier: Modifier = Modifier,
    // OPE-223 (round 4): defaults to Fit (the original behavior — whole
    // square frame visible, letterboxed if the container isn't square)
    // since that's still right for the fullscreen listening/thinking/
    // speaking states. The idle screen split (MainActivity.kt's PetScreen)
    // passes Crop instead, so the tiger fills its entire band edge-to-edge
    // with no letterboxing, at the cost of cropping a bit off the sides of
    // the square source frames.
    contentScale: ContentScale = ContentScale.Fit,
    // OPE-237: lets a caller keep IDLE's animation running even though
    // `state == IDLE` would otherwise freeze it (see OPE-228 below) — used
    // for the tap-to-peek feature, where the whole point is showing the
    // tiger's idle animation at full brightness for a couple seconds. Any
    // other IDLE rendering (i.e. dimmed, blurred-away-in-spirit) stays
    // frozen as the battery fix intended.
    forceAnimate: Boolean = false,
) {
    val frames = FRAMES.getValue(state)
    // OPE-228: IDLE no longer ticks at all (see below), so IDLE_EXTRA_SLOWDOWN
    // only mattered for the old always-animating idle loop — kept as a
    // no-op constant below rather than deleted outright, in case idle
    // animation ever comes back (e.g. a future ambient/ tilt-to-wake variant
    // that isn't blurred).
    val frameDurationMs = ((1000L / FPS.getValue(state)) * ANIMATION_SLOWDOWN).toLong()

    var frameIndex by remember(state) { mutableIntStateOf(0) }

    // OPE-228 (battery audit): IDLE used to loop forever at a real (if slow)
    // frame rate — a recomposition + redraw every ~280ms for as long as the
    // screen sits idle, which can be most of the session. Now that OPE-231
    // dims the tiger while idle anyway, that constant ticking was paying a
    // battery cost for a frame-to-frame difference the owner mostly
    // couldn't see. Freeze on frame 0 while idle instead — LISTENING/
    // THINKING/SPEAKING (the states actually shown at full brightness) keep
    // animating exactly as before. OPE-237: `forceAnimate` (true only
    // during a peek) is an explicit escape hatch from this freeze — the
    // owner asked for the tiger to actually animate during a peek, which
    // is a full-brightness moment despite `state` still being IDLE.
    if (state != PetUiState.IDLE || forceAnimate) {
        LaunchedEffect(state) {
            // Restart clean at frame 0 whenever the state changes
            // (LaunchedEffect cancels the previous loop automatically since
            // its key changed).
            frameIndex = 0
            while (true) {
                delay(frameDurationMs)
                frameIndex = (frameIndex + 1) % frames.size
            }
        }
    } else {
        frameIndex = 0
    }

    Image(
        painter = painterResource(id = frames[frameIndex]),
        contentDescription = null,
        contentScale = contentScale,
        modifier = modifier,
    )
}
