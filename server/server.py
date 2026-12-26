#!/usr/bin/env python3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

HOST = os.environ.get("KAREN_HOST", "0.0.0.0")
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("KAREN_PORT", "8283"))
WEB_ROOT = Path(os.environ.get("KAREN_WEB_ROOT", "/tmp/karen-probe"))
UPLOAD_PATH = Path(os.environ.get("KAREN_UPLOAD_PATH", "/tmp/karen_last_upload.bin"))

WHISPER_BIN = os.environ.get("WHISPER_BIN", "whisper-cli")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434/api/chat")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3.5:9b")
SYSTEM_PROMPT = os.environ.get(
    "KAREN_SYSTEM_PROMPT",
    "You are Karen, a concise retro-terminal voice kiosk. Reply in 1-2 short sentences.",
)


def transcribe_wav(src_path: Path) -> str:
    with tempfile.TemporaryDirectory(prefix="karen_stt_") as tmp:
        tmp_dir = Path(tmp)
        wav_16k = tmp_dir / "audio_16k.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(src_path), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav_16k)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

        out_prefix = tmp_dir / "out"
        cmd = [WHISPER_BIN, "-f", str(wav_16k), "-otxt", "--no-timestamps", "-of", str(out_prefix)]
        if WHISPER_MODEL:
            cmd.extend(["-m", WHISPER_MODEL])

        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        txt_path = Path(f"{out_prefix}.txt")
        if txt_path.is_file():
            return txt_path.read_text(encoding="utf-8", errors="replace").strip()
        return ""


def ask_ollama(transcript: str) -> str:
    payload = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "think": False,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": transcript},
        ],
    }
    req = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return (body.get("message") or {}).get("content", "").strip()


class KarenHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write(f"[{self.address_string()}] " + (fmt % args) + "\n")
        sys.stdout.flush()

    def _send_no_cache_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")

    def _guess_type(self, path: Path) -> str:
        return {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".wav": "audio/wav",
        }.get(path.suffix.lower(), "application/octet-stream")

    def do_GET(self):
        req_path = self.path.split("?", 1)[0]
        rel = "index.html" if req_path in ("", "/") else req_path.lstrip("/")
        file_path = (WEB_ROOT / rel).resolve()
        if WEB_ROOT.resolve() not in file_path.parents and file_path != WEB_ROOT.resolve():
            self.send_error(403, "Forbidden")
            return
        if not file_path.is_file():
            self.send_error(404, "Not Found")
            return
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", self._guess_type(file_path))
        self.send_header("Content-Length", str(len(data)))
        self._send_no_cache_headers()
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/api/voice":
            self.send_error(404, "Not Found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_error(400, "Invalid Content-Length")
            return

        raw = self.rfile.read(length) if length > 0 else b""
        UPLOAD_PATH.parent.mkdir(parents=True, exist_ok=True)
        UPLOAD_PATH.write_bytes(raw)
        mime = self.headers.get("Content-Type", "application/octet-stream")
        self.log_message("POST /api/voice content-type=%s bytes=%d", mime, len(raw))

        transcript = ""
        reply = ""
        error = None
        try:
            if len(raw) > 44:
                transcript = transcribe_wav(UPLOAD_PATH)
                if transcript:
                    reply = ask_ollama(transcript)
                self.log_message("STT=%r OLLAMA=%r", transcript, reply)
        except Exception as exc:
            error = str(exc)
            self.log_message("PIPELINE ERROR: %s", error)

        payload = json.dumps({
            "ok": error is None,
            "bytes": len(raw),
            "transcript": transcript,
            "reply": reply,
            "error": error,
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self._send_no_cache_headers()
        self.end_headers()
        self.wfile.write(payload)


def main():
    WEB_ROOT.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((HOST, PORT), KarenHandler)
    print(f"Karen server listening on http://{HOST}:{PORT} (ollama={OLLAMA_URL}, model={OLLAMA_MODEL})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
