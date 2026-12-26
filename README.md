# Karen Kiosk

A local-first, retro-phosphor voice kiosk pairing a repurposed Android client with a self-hosted Bazzite Linux inference backend. Audio is captured on the device, resampled to 16 kHz mono WAV, transcribed with `whisper-cli`, answered by Ollama (`qwen3.5:9b`), and spoken back on-device.

## Current State

- **End-to-end voice loop:** Verified (device capture -> HTTP `POST /api/voice` -> `ffmpeg` -> `whisper-cli` -> Ollama -> device playback).
- **Burn-in-safe client (`client/index.html`):** Full-screen `#000000` canvas tap target, throttled idle wave (~15 fps), opacity-only radial phosphor glow (replaced `inset box-shadow` animations that stalled the Adreno 320 GPU), SVG spinner during upload, and hidden `?debug=1` / `localStorage` HUD.
- **Native TTS:** Confirmed `window.speechSynthesis` works on Android 5.0.1 after pinning Google TTS (`com.google.android.tts`).
- **Browser ceiling confirmed:** Stock Samsung Internet on Lollipop has no per-origin site permissions UI and cannot permanently suppress `getUserMedia` prompts or lock out address-bar reveals.
- **Android wrapper in progress (`android/karen-kiosk-webview/`):** Minimal `WebView` starter that auto-grants `RESOURCE_AUDIO_CAPTURE` for the configured Bazzite host and enforces sticky immersive mode.
- **Open issues:** Investigating `whisper-cli` accuracy regressions/clipping on short utterances, tuning `SILENCE_MS` / `SILENCE_THRESHOLD`, and adding Gradle build files + boot auto-start to the APK.

## Architecture

```text
[Samsung Galaxy S4 / WebView]
  ├── WebAudio (48 kHz PCM / WAV) ──▶ POST /api/voice ──▶ [Bazzite Server]
  │                                                            ├── ffmpeg (16 kHz mono)
  │                                                            ├── whisper-cli (Distrobox)
  │                                                            └── Ollama (qwen3.5:9b)
  └── speechSynthesis (Google TTS) ◀── JSON {transcript, reply} ◀┘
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
2. Add Gradle wrapper/build files (`settings.gradle`, `build.gradle`), build the debug APK, and install:

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
adb shell am start -n com.valis.karenkiosk/.MainActivity
```

## Contributing

1. Fork or branch from `main` using a short descriptive name (e.g., `fix/vad-silence-tuning`, `feat/webview-gradle`).
2. Keep client changes dependency-free and Lollipop-compatible (ES5 syntax in `client/index.html`, no heavy CSS paint animations).
3. Test audio changes against real captures using `ffprobe` and `volumedetect` before changing `whisper-cli` flags.
4. Update `HANDOFF.md` when completing a milestone or changing hardware/endpoint assumptions, and open a PR with the exact ADB/server verification steps run.

