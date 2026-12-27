# Karen Kiosk

A local-first, retro-phosphor voice kiosk pairing a repurposed Android client with a self-hosted Bazzite Linux inference backend. Audio is captured on the device, resampled to 16 kHz mono WAV, transcribed with `whisper-cli`, routed by Ollama (`llama3.2:3b` tool router with deterministic confirmations, `qwen3.5:9b` freeform chat fallback), and spoken back on-device.

## Current State

- **End-to-end voice loop:** Verified (device capture -> HTTP `POST /api/voice` -> `ffmpeg` -> `whisper-cli` -> Ollama -> device playback).
- **Burn-in-safe client (`client/index.html`):** Full-screen `#000000` canvas tap target, static glowing flat line at rest (3.5 px core over two soft-glow strokes; no idle animation), SVG spinner during upload, live timer widget, and hidden `?debug=1` / `localStorage` HUD. After 5 untouched minutes a "TAP TO TALK" screensaver takes over (black panel, strip hidden): the label holds ~5 s, slowly dips, and re-appears at a new random position each cycle — burn-in protection via relocation + dark duty. Any tap leaves it and re-arms the timer; an alarm outranks it.
- **Listening screen:** tapping shows a centered LISTENING status, the full-screen phosphor wash now pulses with the mic RMS in real time (JS-driven `#glow` opacity, `GLOW_FLOOR`/`GLOW_GAIN`), and a 3 s post-tap grace keeps the mic open before the 1400 ms silence auto-stop can fire (a tap still stops instantly).
- **Blur bands:** centered visuals (panel text, LISTENING, wait spinner) get a canvas-composited blur band behind them — the resting line reads defocused and dim (`drawImage` 8x pyramid + dim per overlay; `backdrop-filter` does not exist in WebView 43). Tapping for a new prompt clears stale panels (only panels the server arms after the tap show).
- **Karen-only speaking wave:** a show-faithful burst wave — sharp triangle spikes that take shape in place inside a central band, flat line kept on both ends, the tallest spike at a random spot each burst, and a near-flat line during pauses. Only animates while Karen's native TTS speaks; the APK's `UtteranceProgressListener` reports start/end to the page (`window.__karenTts(seq, on)`; a stale `onDone` from a flushed utterance can't clobber its replacement). The burst timing is planned from the spoken reply text (per-word bursts + word/sentence gaps — the page cannot sample the native TTS stream), with an ad-hoc fallback when no text is known. A duration-estimate watchdog releases the wave if an engine never calls back.
- **Repeating timer alarm:** a fired timer is an alarm, not an announcement — red `TIMER UP` overlay with the timer name pulses while every ~9 s cycle plays two-tone beeps plus a spoken "Timer X finished." reminder, repeating until a screen tap dismisses (the acknowledge tap is swallowed, never the record trigger). Multiple fired timers accumulate into one alarm; only fires from the last 2 min arm it (the server stops shipping fire events older than 10 min).
- **Timer naming:** named timers are capitalized per the household list convention ("pasta" → `Pasta`); unnamed timers stay `timer1`, `timer2`.
- **Request-driven display panels:** the static weather line is gone (burn-in hazard). The server now delivers timestamped panels via `/api/state` — big clock and SVG weather + temp hold up to 180 s (burn-in handled by expiry), shopping confirmation holds 15 s and shows the item name; panels are flex-centered with vh-based sizing for the landscape screen, fade in opacity-only (no infinite animations), and expire back to the idle wave. Colon blink retained on the clock only. Verified live on the S4.
- **Deterministic-first command layer (`server/server.py`):** imperative classes (shopping add/remove, timer set/cancel, time, weather, headlines) match locally with regexes and run the real tool before the router sees anything; only unstructured requests fall through to LLM routing. Kills the false-compliance mode where a missed tool call made the chat model *claim* it complied.
- **Remove confirmation gate:** a shopping remove never leaves without an explicit yes — Karen asks "Remove X from the shopping list?", arms a 30 s pending confirm (`REMOVE?` panel with a SAY YES OR NO hint), and only queues the bridge delete on `yes` (or re-asks/cancels on `no`, expiry, or a superseding command). Bare yes/no with nothing armed answers "Nothing to confirm." and never reaches the router. Verified end-to-end with real deletions and all four gate paths (confirm/cancel/supersede/timeout).
- **Knowledge bypass:** general-knowledge questions (who/what/how/why, explain/define/translate, "tell me about") go straight to the chat model — the 3B router misfired the nearest tool (headlines) on them. Turns mentioning tool nouns (shopping, timer, weather, news, time) stay on the router path until real query tools exist.
- **Native TTS bridge:** the APK exposes Google TTS to the page as `window.KarenTTS` (`@JavascriptInterface`); WebView 43's `speechSynthesis` is a silent no-op on Android 5.0.1.
- **Browser ceiling confirmed:** Stock Samsung Internet on Lollipop has no per-origin site permissions UI and cannot permanently suppress `getUserMedia` prompts or lock out address-bar reveals.
- **Android kiosk wrapper (`android/karen-kiosk-webview/`):** shipped — auto-grants `RESOURCE_AUDIO_CAPTURE` for the configured host, enforces sticky immersive mode, pins landscape (`screenOrientation="landscape"` — an unpinned activity let the accelerometer flip the page on the bench-lying S4), `singleTask` + `BOOT_COMPLETED` receiver, and a native phosphor loading screen (Wi-Fi/server wait + burn-in-safe pulse + timeouts).
- **Open issues:** Whisper mishearings are now content-safety relevant — "cereal"→"serial" on add and "serial"→"cereal" on remove happened back-to-back in one bench session (see HANDOFF). Also open: `whisper-cli` accuracy/short-utterance tuning, `SILENCE_MS` / `SILENCE_THRESHOLD`, router-model personality tuning, DHCP reservation for the Bazzite IP hardcoded in the APK. Shopping removes are case-insensitive by AppleScript `whose` semantics; adds are FirstCap.

## Architecture

```text
[Samsung Galaxy S4 / WebView]
  ├── WebAudio (48 kHz PCM / WAV) ──▶ POST /api/voice ──▶ [Bazzite Server]
  │                                                            ├── ffmpeg (16 kHz mono)
  │                                                            ├── whisper-cli (Distrobox)
  │                                                            └── Ollama (qwen3.5:9b)
  └── KarenTTS bridge (native TextToSpeech) ◀── JSON {transcript, reply} ◀┘
```

## Environment Setup

### Backend (Bazzite Linux + Ubuntu Distrobox)

1. Place `server/server.py` on the Bazzite host and verify `ffmpeg`, `whisper-cli`, and the target `ggml-*.en.bin` model are reachable.
2. Run Ollama as a user service (inside the Distrobox/network setup) with `qwen3.5:9b` pulled.
3. Start the HTTP server listening on your LAN interface so the kiosk can reach `/api/voice`.

### Client (Browser Probe)

1. Serve `client/index.html` from the backend host.
2. Open `http://<bazzite-host>:<port>/` (or append `?debug=1` for `YOU:` / `KAREN:` and status readouts).
3. If using Android 5.0.1 TTS, verify the default engine via ADB:

```bash
adb shell settings put secure tts_default_synth com.google.android.tts
```

### Android Kiosk Wrapper (`android/karen-kiosk-webview/`)

1. Update `KAREN_URL` and `ALLOWED_HOST` in `MainActivity.java` to match your Bazzite IP/hostname.
2. Build the debug APK with Android Studio's bundled JDK 11 (system Java 1.8 is too old) and install:

```bash
JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home" ./gradlew assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
adb shell am start -n com.valis.karenkiosk/.MainActivity
```

### Boot Auto-Start (rooted S4)

The phone boots straight into Karen via KingRoot's boot hook running
`/data/local/karen-boot.sh`, which launches `com.valis.karenkiosk/.MainActivity`
the moment `sys.boot_completed` sets. The network wait lives in the app
(loading screen with burn-in-safe pulse), not in the script.

Gotchas:

- The tracked script copy is `android/s4-scripts/karen-boot.sh` — keep the
  device and repo copies in sync.
- `/data/local` is root-only on this build: stage edits under
  `/data/local/tmp/` with `adb push`, then install with
  `adb shell "su -c 'cp /data/local/tmp/karen-boot-new.sh /data/local/karen-boot.sh && chmod 755 /data/local/karen-boot.sh'"`.
- `svc wifi disable|enable` is silently ignored by the shell uid here — run it
  as `su -c 'svc wifi enable'` (root).
- Verify a boot with `adb shell cat /data/local/tmp/karen-boot.log` (expects
  `Status: ok` and `RC=0`).

## Contributing

1. Fork or branch from `main` using a short descriptive name (e.g., `fix/vad-silence-tuning`, `feat/webview-gradle`).
2. Keep client changes dependency-free and Lollipop-compatible (ES5 syntax in `client/index.html`, no heavy CSS paint animations).
3. Test audio changes against real captures using `ffprobe` and `volumedetect` before changing `whisper-cli` flags.
4. Update `HANDOFF.md` when completing a milestone or changing hardware/endpoint assumptions, and open a PR with the exact ADB/server verification steps run.

