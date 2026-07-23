# Avatar & Animation Spec (OPE-199 / OPE-205)

Plan for Pip's on-watch avatar: hand-drawn PNG frame-sequences per UI state,
played back with a Compose ticker, wired to the real pipeline instead of the
old tap-to-cycle placeholder in `MainActivity.kt`.

**Status: implemented.** Assets landed (generated from the sprite sheet
prompts below, then cropped) and are wired up — see `PetAvatar.kt`,
`MainActivity.kt`'s hoisted `uiState`, and `res/drawable/pet_*.png`. The
sections below are kept as the reference spec (asset requirements, prompts)
in case new states or a redraw are needed later; the "Code integration
plan" section now describes what was actually built, not a future plan.

**Actual shipped frame counts** (idle ended up with 3 hand-drawn frames
instead of the planned 4 — `PetAvatar` doesn't require a fixed count per
state, it just loops whatever `frames[state]!!.size` is):

| State | Frames shipped |
|---|---|
| `IDLE` | 3 |
| `LISTENING` | 4 |
| `THINKING` | 4 |
| `SPEAKING` | 4 |

Shipped resolution is 128x128px (not the originally-specced 480x480px) —
still transparent PNG, still consistent framing across frames; noting the
deviation here in case it ever needs revisiting for sharpness on a bigger
watch face.

## States

Matches the existing `PetUiState` enum in `MainActivity.kt` — four states,
no new ones added by this spec:

| State | When | Feel |
|---|---|---|
| `IDLE` | Default; not listening, not waiting on a reply, nothing playing | Calm, ambient — breathing/blinking loop |
| `LISTENING` | Talk button held, mic capturing | Alert, perky — ears up / eyes wide |
| `THINKING` | Button released, waiting on the server's reply (utterance sent, no audio back yet) | Distracted, swirly — fits the "trippy" persona (soul.md) |
| `SPEAKING` | Reply audio is playing | Animated mouth/expression, energetic |

## Asset format

- **Raster PNG, transparent background.**
- **Canvas: 480x480px per frame.** Gives headroom above the watch's physical
  resolution at typical density scaling (Pixel Watch 3) so nothing looks
  soft when Compose renders it down. Compose will display it at a fixed
  logical size (~160dp square, TBD when the avatar is laid out on-screen —
  round watch face, so keep the subject within a centered ~85% safe circle
  so nothing gets clipped by the bezel).
- **Consistent framing across every frame in every state** — same canvas
  size, same character scale/position, so swapping frames doesn't cause the
  avatar to jump or drift. A blink or mouth-flap should be the only thing
  that changes frame-to-frame; the character's position/size on the canvas
  should not.

## Character

**Tiger face.** Orange fur, black stripes, white muzzle/cheeks, round
expressive eyes, small rounded ears — head/face only (no body needed), cute
and readable at small watch size. See the shared style block in the sprite
sheet prompts below — reuse it verbatim across all four generations so the
character stays consistent state-to-state (same proportions/colors/style),
not four different-looking tigers.

## Frame sequences

Every state is exactly **4 frames**, generated as one 2x2 sprite sheet (see
below) and then cropped into 4 individual files. This is a deliberate
change from an earlier draft of this doc that suggested 6 frames for
idle/thinking — standardizing on 4 keeps every state a single sprite sheet
generation instead of some states needing two:

| State | Frames | Suggested fps | Loop feel |
|---|---|---|---|
| `IDLE` | 4 | 8 | Slow breathing/blink loop, ~0.5s cycle |
| `LISTENING` | 4 | 10 | Quick, alert loop, ~0.4s cycle |
| `THINKING` | 4 | 6 | Slower, swirly/spacey loop (trippy) |
| `SPEAKING` | 4 | 12 | Fast mouth-flap loop, ~0.33s cycle |

Every state's frame sequence **loops continuously** while that state is
active — there's no fixed "play once" animation, since we don't know in
advance how long listening/thinking/speaking will last.

## Generating frames as 2x2 sprite sheets

Each state is generated as **one image**: a 2x2 grid, 4 equal square cells,
no gutters/borders/labels between them, transparent background. Read in
loop order **top-left → top-right → bottom-left → bottom-right → (loops
back to top-left)**. Full prompts are below (see "Sprite sheet prompts").

After generating, **crop each sheet into 4 separate square PNGs** (any image
editor / `python -m PIL` / `magick` one-liner works) before dropping them
into `res/drawable/` — the Compose code plan (below) plays back individual
per-frame files, it doesn't slice a sprite sheet at runtime, so the sheet is
just a generation-time convenience, not the shipped asset format.

## File naming & location

```
wearos-app/app/src/main/res/drawable/pet_<state>_<NN>.png
```

- `<state>` — lowercase: `idle`, `listening`, `thinking`, `speaking`.
- `<NN>` — zero-padded 2-digit frame index, `01`-`04`, in loop order
  (top-left=`01`, top-right=`02`, bottom-left=`03`, bottom-right=`04`).
- Example for idle: `pet_idle_01.png` … `pet_idle_04.png`.
- Android resource name rules: lowercase letters, digits, underscores only
  (no spaces/dashes/capitals) — the pattern above already satisfies this.
- Single `drawable/` folder (not density-specific `drawable-hdpi/` etc.) is
  fine for a one-device target; revisit only if the app ever needs to
  support other watch models/densities.
- Keep the raw 2x2 sheets around too if you want (e.g. `wearos-app/art/pet_<state>_sheet.png`)
  in case a frame needs re-cropping later — not required, just convenient.

## Code integration (implemented)

1. **`PetAvatar` composable** (`PetAvatar.kt`): takes `state: PetUiState`,
   holds `frameIndex` via `remember(state) { mutableIntStateOf(0) }`, and a
   `LaunchedEffect(state)` that resets `frameIndex` to 0 and loops
   `delay(frameDurationMs); frameIndex = (frameIndex + 1) % frames.size` for
   as long as that state stays current (the effect is cancelled/restarted
   automatically by Compose when `state` changes, which is what makes the
   new state's loop start clean at frame 0 instead of picking up mid-loop).
   Renders `Image(painterResource(frames[frameIndex]), ...)`.
2. **`FRAMES: Map<PetUiState, List<Int>>`** in `PetAvatar.kt` maps each
   state to its ordered list of `R.drawable.pet_..._NN` resource ids;
   **`FPS: Map<PetUiState, Int>`** alongside it holds each state's playback
   rate.
3. **`PetUiState` lifted out of `PetScreen`'s local `remember` and into
   `MainActivity`** as `private val uiState = mutableStateOf(PetUiState.IDLE)`,
   passed down to `PetScreen(state = uiState.value, ...)`, driven by real
   pipeline events:
   - `handlePressStart()` → `LISTENING` (only once the permission check
     passes, so a denied permission doesn't flash the avatar into listening
     for a capture that never starts)
   - `handlePressEnd()` → `THINKING`
   - first `onAudioChunk()` call of a reply (the pre-existing
     `audioPlayer == null` check) → `SPEAKING`
   - `onReplyComplete()` → `IDLE` (unconditionally — whether or not the
     reply actually had audio)
   - `onDisconnected()` / `onError()` → still out of scope, belongs to
     OPE-206 (reconnect/error handling), which may add its own state(s)
     later (e.g. a `DISCONNECTED` state).
4. `PetScreen`'s `Text(text = "🐾")` placeholder replaced with
   `PetAvatar(state = state, modifier = Modifier.size(96.dp))`.

No crossfade between states — switching state cuts straight to the new
loop's frame 0. Can revisit if hard cuts look jarring on-device; not
verified yet since this was built/reviewed without access to the Android
SDK (no `gradlew` build or on-device run performed as part of this change —
build and test on-device before considering this fully done).

## Sprite sheet prompts

**Shared style block** — prepend this to every one of the four prompts
below, unchanged, so the tiger looks like the same character across all
four sheets:

> Cute chibi tiger face, head only, centered, orange fur with black
> stripes, white muzzle and cheeks, big round expressive eyes, small
> rounded ears, flat vector illustration style, bold clean black outlines,
> flat cel-shaded coloring, no gradients, simple sticker/emoji aesthetic,
> transparent background, no shadow, no background elements unless
> specified. 2x2 grid sprite sheet, four equal square cells, no dividing
> lines, no borders, no labels, no numbers, no watermark, uniform lighting
> and color across all four cells. The tiger's head is the exact same size
> and position in every cell — only the specified detail changes
> frame-to-frame, nothing else drifts or rescales.

### 1. Idle (breathing/blink loop)

```
[shared style block]

Four-frame idle breathing/blink loop, read top-left, top-right,
bottom-left, bottom-right, then loops back to top-left:
top-left: eyes open, calm relaxed neutral expression, ears at rest.
top-right: eyes open, very slight upward head tilt, content expression.
bottom-left: eyes half-closed, starting a slow blink.
bottom-right: eyes fully closed in a soft blink, peaceful expression —
loops seamlessly back into top-left's open eyes.
```

### 2. Listening (alert, ears up)

```
[shared style block]

Four-frame alert "listening" loop, read top-left, top-right, bottom-left,
bottom-right, then loops back to top-left:
top-left: eyes wide open, ears perked upright, attentive forward stare.
top-right: eyes wide, slight head tilt to one side as if catching a sound,
one ear rotated slightly toward the tilt.
bottom-left: eyes wide, head tilted back to center, both ears fully
perked and forward.
bottom-right: eyes wide, tiny alert forward lean, ears perked, most
heightened-attention frame of the loop — loops back to top-left.
```

### 3. Thinking (trippy, swirly — matches soul.md's persona)

```
[shared style block]

Four-frame surreal "thinking" loop with a psychedelic trippy feel, read
top-left, top-right, bottom-left, bottom-right, then loops back to
top-left. A small swirling spiral / soft colorful psychedelic wisp element
is allowed near the head in this animation only (unlike the other three,
which have no background elements):
top-left: eyes looking up and to one side, faint small spiral wisp
starting to appear near one ear, dreamy expression.
top-right: eyes looking up further, spiral wisp slightly larger and
rotated, mouth in a small "hmm" shape.
bottom-left: eyes half-lidded and slightly crossed/dazed, spiral wisp
now wrapping partway around the head, colors in the wisp gently shifting.
bottom-right: eyes fully dazed with tiny spiral shapes reflected in the
pupils, wisp fully swirling around the head, playful spaced-out
expression — loops back to top-left as the wisp fades again.
```

### 4. Speaking (mouth-flap, energetic)

```
[shared style block]

Four-frame energetic "speaking" mouth-flap loop, read top-left, top-right,
bottom-left, bottom-right, then loops back to top-left:
top-left: mouth closed, bright engaged eyes, mid-expression.
top-right: mouth slightly open, small gap, mid-speech shape.
bottom-left: mouth wide open in an enthusiastic open shape, eyes bright
and animated.
bottom-right: mouth open in a different mid-sized shape (varied from
top-right, not identical) to sell natural mouth movement — loops back to
top-left's closed mouth.
```

## Optional / nice-to-have (not required for OPE-199/OPE-205 to ship)

Not part of the required set above — flagging in case there's appetite
later, but the four states above are what the code actually wires up today:

- **Occasional idle variant** (e.g. an "ear twitch" or "yawn" sheet swapped
  in randomly instead of the standard idle loop) for more life on long idle
  stretches.
- **A one-shot "greeting" animation** on fresh WebSocket connect — would
  need a new transient state, not part of `PetUiState` today.
- **A `DISCONNECTED`/error face** — natural pairing with OPE-206
  (reconnect/error handling), which doesn't exist yet either.
