# AI Pet — Wear OS app (OPE-194 scaffold)

Minimal Compose for Wear OS project targeting the Pixel Watch 3 (Wear OS
5.1 / API 35, minSdk 30). Currently just a placeholder screen with a pet
label, a state indicator, and a "Talk" button that cycles through
Idle → Listening → Thinking → Speaking locally (no real pipeline wired up
yet — that's OPE-195 onward).

## Opening this project

This scaffold was created by hand (not via Android Studio's project
wizard), so it's missing the Gradle wrapper binary (`gradlew` /
`gradle-wrapper.jar`), which isn't practical to generate outside of
Android Studio or a machine with Gradle installed.

1. Open Android Studio (Ladybug or newer recommended).
2. **File → Open...** and select this `wearos-app` folder.
3. Android Studio will detect the missing wrapper and offer to create one
   automatically — accept that, or if it doesn't prompt, run
   **File → Sync Project with Gradle Files** and it should self-heal.
4. Let Gradle sync (first sync will download AGP/Kotlin/Compose
   dependencies — can take a few minutes).

## Running on your Pixel Watch 3

1. On the watch: **Settings → Developer options → ADB debugging** and
   **Wireless debugging** (enable Developer options first via
   **Settings → About → tap Build number 7 times** if you haven't already).
2. Pair the watch with Android Studio via **Wireless debugging → pair with
   pairing code**, matching the IP/port Android Studio's device manager
   shows.
3. Select the watch as the run target and hit Run — no phone companion
   app is required (`com.google.android.wearable.standalone` is set to
   `true` in the manifest).

## Package structure

- `app/src/main/java/com/aipet/wear/MainActivity.kt` — the whole app so
  far: `PetScreen` composable, `PetUiState` enum, `AiPetTheme`.
- `app/src/main/AndroidManifest.xml` — already declares the permissions
  the next few tickets will need (`RECORD_AUDIO`, `INTERNET`,
  `ACCESS_NETWORK_STATE`, foreground service) so they don't need to be
  added later.

## What's next (see Linear project "AI Pet — Wear OS Companion")

- OPE-195: push-to-talk mic capture with a foreground service
- OPE-196: WebSocket client streaming PCM audio to the Mac server
- OPE-197: mDNS discovery of the Mac server (`_aipet._tcp.local.`,
  matches `server.py` from OPE-192)
- OPE-198: `AudioTrack` streaming playback of the reply audio
- OPE-199: wire real pipeline state into `PetUiState` instead of the
  tap-to-cycle placeholder
