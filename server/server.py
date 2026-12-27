#!/usr/bin/env python3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode
import json
import re
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET

HOST = os.environ.get("KAREN_HOST", "0.0.0.0")
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("KAREN_PORT", "8283"))
WEB_ROOT = Path(os.environ.get("KAREN_WEB_ROOT", "/tmp/karen-probe"))
UPLOAD_PATH = Path(os.environ.get("KAREN_UPLOAD_PATH", "/tmp/karen_last_upload.bin"))
STATE_PATH = Path(os.environ.get("KAREN_STATE_PATH", "/tmp/karen-tools-state.json"))

WHISPER_BIN = os.environ.get("WHISPER_BIN", "whisper-cli")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434/api/chat")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2:3b")
CHAT_MODEL = os.environ.get("KAREN_CHAT_MODEL", "qwen3.5:9b")
SYSTEM_PROMPT = os.environ.get(
    "KAREN_SYSTEM_PROMPT",
    "You are Karen, a concise retro-terminal voice kiosk assistant. "
    "Call a tool ONLY when the user explicitly asks about timers, weather, news headlines, "
    "or the shopping list. Never call a tool for greetings or small talk. "
    "When you do not call a tool, answer conversationally in one or two short sentences.",
)

WORD_NUMBERS = {
    "one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90, "half": 0.5,
}
_NUMBER_STEMS = (("hour", 3600), ("hr", 3600), ("min", 60), ("sec", 1))
_UNIT_WORDS = {"s", "ss", "sec", "secs", "second", "seconds", "m", "min", "mins", "minute",
               "minutes", "h", "hr", "hrs", "hour", "hours", "timer", "time"}
_TOKEN_RE = re.compile(r"[a-z0-9.]+")


def _unit_multiplier(word: str):
    word = word.partition(".")[0]
    for stem, mult in _NUMBER_STEMS:
        if word.startswith(stem):
            return mult
    return None


def _number_value(token: str):
    if token[0].isdigit():
        try:
            return float(token)
        except ValueError:
            return None
    return WORD_NUMBERS.get(token)


def extract_duration_seconds(text: str):
    # Token-walk instead of a composed unit regex: CPython 3.14's re scanner
    # silently drops digit-match alternatives in r"\d+|[a-z]+"-style scans.
    total, found = 0.0, False
    tokens = [tok for tok in _TOKEN_RE.findall((text or "").lower()) if tok != "."]
    for i, token in enumerate(tokens):
        value = _number_value(token)
        if value is None or i + 1 >= len(tokens):
            continue
        multiplier = _unit_multiplier(tokens[i + 1])
        if multiplier is None:
            continue
        total += value * multiplier
        found = True
    if not found or total <= 0:
        return None
    return int(round(total))


def phrase_duration(secs: int) -> str:
    secs = int(secs)
    if secs < 60:
        return f"{secs} second" + ("" if secs == 1 else "s")
    mins, rem = divmod(secs, 60)
    if mins < 60:
        parts = []
        if mins:
            parts.append(f"{mins} minute" + ("" if mins == 1 else "s"))
        if rem:
            parts.append(f"{rem} second" + ("" if rem == 1 else "s"))
        return " and ".join(parts)
    hours, mins = divmod(mins, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour" + ("s" if hours > 1 else ""))
    if mins:
        parts.append(f"{mins} minute" + ("s" if mins > 1 else ""))
    return " and ".join(parts)

WEATHER_LAT = os.environ.get("KAREN_LAT", "45.52")
WEATHER_LON = os.environ.get("KAREN_LON", "-122.68")
FEED_URL = os.environ.get("KAREN_FEED_URL", "https://feeds.npr.org/1001/rss.xml")
REMINDERS_URL = os.environ.get("KAREN_REMINDERS_URL", "")
REMINDERS_TOKEN = os.environ.get("KAREN_BRIDGE_TOKEN", "")

CACHE_TTL_S = 600

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "start_timer",
            "description": "Start a named countdown timer. Always use this for any timer request.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short label shown on screen, e.g. pasta"},
                    "seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
                },
                "required": ["name", "seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_timer",
            "description": "Cancel a named timer.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_time",
            "description": "Current local time.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Current local weather conditions.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_headlines",
            "description": "Today's top news headlines.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_shopping_list",
            "description": "Add or remove an item on the shared family shopping list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["add", "remove"]},
                    "item": {"type": "string"},
                },
                "required": ["action", "item"],
            },
        },
    },
]

WEATHER_CODES = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain",
    65: "heavy rain", 71: "light snow", 73: "snow", 75: "heavy snow", 80: "light showers",
    81: "showers", 82: "heavy showers", 95: "thunderstorm", 96: "thunderstorm with hail",
}

_state_lock = threading.Lock()
_state = {"timers": [], "weather": {}, "headlines": [], "shopping": {}}
_cache = {}


def load_state():
    global _state
    try:
        if STATE_PATH.is_file():
            with open(STATE_PATH, "r", encoding="utf-8") as fh:
                _state = json.loads(fh.read())
    except (OSError, ValueError) as exc:
        print(f"[state] load failed: {exc}", flush=True)


def persist_state():
    try:
        tmp = STATE_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_state, fh)
        tmp.replace(STATE_PATH)
    except OSError as exc:
        print(f"[state] persist failed: {exc}", flush=True)


def now_ms():
    return int(time.time() * 1000)


def public_state():
    cur = now_ms()
    with _state_lock:
        timers, expired = [], []
        for t in _state.get("timers", []):
            (expired if t["end_ms"] <= cur else timers).append(t)
        if expired:
            fired = _state.setdefault("fired", [])
            for t in expired:
                fired.append({
                    "name": t["name"],
                    "fired_ms": t["end_ms"],
                    "duration_ms": t["duration_ms"],
                })
            del fired[:-20]
            _state["timers"] = timers
            persist_state()
    fired = list(_state.get("fired") or [])
    return {
        "timers": [{
            "name": t["name"],
            "remaining_ms": t["end_ms"] - cur,
            "duration_ms": t["duration_ms"],
        } for t in timers],
        "fired": fired,
        "weather": _state.get("weather") or {},
        "headlines": _state.get("headlines") or [],
        "shopping": _state.get("shopping") or {},
    }


def sweep_and_persist():
    # Expired timers are consumed by public_state (records fired events);
    # keep the same name so callers just trigger a state refresh.
    public_state()


def weather_now():
    with _state_lock:
        if _cache.get("weather", 0) > time.time():
            cached = dict(_state.get("weather") or {})
            if cached:
                return cached
    url = "https://api.open-meteo.com/v1/forecast?" + urlencode({
        "latitude": WEATHER_LAT,
        "longitude": WEATHER_LON,
        "current": "temperature_2m,weather_code,apparent_temperature,relative_humidity_2m",
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
    })
    with urllib.request.urlopen(url, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    cur = data["current"]
    code = WEATHER_CODES.get(int(cur["weather_code"]), "cloudy")
    record = {
        "summary": f"{cur['temperature_2m']:.0f} F, {code}, feels like {cur['apparent_temperature']:.0f} F, "
                   f"humidity {cur['relative_humidity_2m']:.0f} percent",
        "temp_f": cur["temperature_2m"],
        "feels_f": cur["apparent_temperature"],
        "humidity": cur["relative_humidity_2m"],
        "text": code,
        "fetched_ts": int(time.time()),
    }
    with _state_lock:
        _cache["weather"] = time.time() + CACHE_TTL_S
        _state["weather"] = record
    return record


def headlines_now():
    with _state_lock:
        if _cache.get("headlines", 0) > time.time():
            cached = list(_state.get("headlines") or [])
            if cached:
                return cached
    with urllib.request.urlopen(FEED_URL, timeout=10) as resp:
        tree = ET.fromstring(resp.read())
    titles = []
    for item in tree.iter("item"):
        title = (item.findtext("title") or "").strip()
        if title:
            titles.append(title)
        if len(titles) >= 3:
            break
    if not titles:
        raise RuntimeError("No headlines in feed")
    with _state_lock:
        _cache["headlines"] = time.time() + CACHE_TTL_S
        _state["headlines"] = titles
    return titles


def _bridge_headers():
    headers = {"Content-Type": "application/json"}
    if REMINDERS_TOKEN:
        headers["X-Karen-Token"] = REMINDERS_TOKEN
    return headers


def _poll_shopping_job(opid, last_op):
    base = REMINDERS_URL.rsplit("/", 1)[0] + "/result/"
    req = urllib.request.Request(
        base + opid,
        headers=_bridge_headers(),
        method="GET",
    )
    deadline = time.time() + 150
    status = "timeout"
    while time.time() < deadline:
        time.sleep(2)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            st = body.get("status", "pending")
            if st not in ("pending", "queued"):
                status = st
                break
        except Exception:
            continue
    with _state_lock:
        _state["shopping"] = {"status": status, "last_op": last_op}
        persist_state()


def shopping_update(action, item):
    last_op = f"{action}:{item}"
    if not REMINDERS_URL:
        with _state_lock:
            _state["shopping"] = {"status": "bridge_offline", "last_op": last_op}
            persist_state()
        return f"The shopping list bridge is offline; I could not {action} {item}."
    try:
        req = urllib.request.Request(
            REMINDERS_URL,
            data=json.dumps({"action": action, "item": item, "list": "Shopping"}).encode("utf-8"),
            headers=_bridge_headers(),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if body.get("status") == "queued":
            # Removes scan the whole iCloud list (~1 min), so they land as a
            # background job; confirm initiation now, final status reaches
            # /api/state via the poller.
            opid = str(body.get("opid", ""))
            with _state_lock:
                _state["shopping"] = {"status": "pending", "last_op": last_op}
                persist_state()
            threading.Thread(target=_poll_shopping_job, args=(opid, last_op), daemon=True).start()
            return f"Removing {item} from the shopping list."
        with _state_lock:
            _state["shopping"] = {"status": "ok", "last_op": last_op, "list": body}
            persist_state()
        return f"Added {item} to the shopping list." if action == "add" else f"Removed {item} from the shopping list."
    except Exception as exc:
        with _state_lock:
            _state["shopping"] = {"status": f"error:{exc}"[:80], "last_op": last_op}
            persist_state()
        return f"I could not {action} {item}; the shopping list bridge failed."


def execute_tool(name, args, transcript=""):
    with _state_lock:
        timers = _state.setdefault("timers", [])
    if name == "start_timer":
        # TTS-safe label: the 3B names unnamed timers by their duration
        # ("5_seconds"), which TTS reads as "five underscore seconds".
        label = " ".join(re.sub(r"[^A-Za-z ]", " ", str(args.get("name", ""))).split())[:24].lower()
        unnamed = not label or label in _UNIT_WORDS
        try:
            secs = int(args.get("seconds", 60))
        except (TypeError, ValueError):
            secs = None
        parsed = extract_duration_seconds(transcript)
        if parsed is not None:
            secs = parsed
        if secs is None:
            secs = 60
        secs = max(1, min(86400, secs))
        if unnamed:
            with _state_lock:
                label = f"timer{1 + len([t for t in timers if str(t['name']).startswith('timer')])}"
        with _state_lock:
            timers[:] = [t for t in timers if t["name"].lower() != label.lower()]
            timers.append({"name": label, "end_ms": now_ms() + secs * 1000, "duration_ms": secs * 1000})
            persist_state()
        if unnamed:
            return f"Timer {label[5:]} started for {phrase_duration(secs)}."
        return f"Timer {label} started for {phrase_duration(secs)}."
    if name == "cancel_timer":
        label = str(args.get("name", ""))[:24].strip().lower()
        if not label:
            return "No timer name given."
        with _state_lock:
            before = len(timers)
            timers[:] = [t for t in timers if t["name"].lower() != label]
            persist_state()
            removed = before - len(timers)
        if removed:
            return f"Timer {label} cancelled."
        return f"There is no {label} timer running."
    if name == "get_time":
        return "It is " + time.strftime("%I:%M %p").lstrip("0") + "."
    if name == "get_weather":
        try:
            record = weather_now()
        except Exception:
            return "I could not fetch weather right now."
        return (
            f"It is currently {record['temp_f']:.0f} degrees, {record['text']}, "
            f"and it feels like {record['feels_f']:.0f} degrees."
        )
    if name == "get_headlines":
        try:
            titles = headlines_now()
        except Exception:
            return "I could not fetch headlines right now."
        spoken = " ".join(f"{title}." for title in titles[:2])
        return f"Top headlines: {spoken}"
    if name == "update_shopping_list":
        return shopping_update(str(args.get("action", "add")), str(args.get("item", ""))[:64])
    return f"I do not have a tool called {name}."


def _chat(msgs, model=None, with_tools=True):
    payload = {
        "model": model or OLLAMA_MODEL,
        "stream": False,
        "think": False,
        "keep_alive": "30m",
        "messages": msgs,
    }
    if with_tools:
        payload["tools"] = TOOLS
    req = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ask_ollama(transcript):
    # One model round: route to tools, then speak deterministic confirmations.
    # llama3.2:3b routes tools but its freeform text is unreliable (schema-JSON
    # junk, misrouted tool calls on greetings), so any turn with no tool call
    # falls through to the chat model for freeform speech.
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": transcript}]
    body = _chat(msgs)
    msg = body.get("message") or {}
    tool_calls = msg.get("tool_calls") or []
    print(f"[ask] tool_calls={len(tool_calls)} content_len={len(msg.get('content', ''))}", flush=True)
    if not tool_calls:
        body = _chat(msgs, model=CHAT_MODEL, with_tools=False)
        text = ((body.get("message") or {}).get("content") or "").strip()
        print(f"[ask] chat_fallback content_len={len(text)}", flush=True)
        return text or "Sorry, I did not catch that. Please try again."
    parts = []
    for call in tool_calls:
        fn = (call or {}).get("function") or {}
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except ValueError:
                args = {}
        result = execute_tool(fn.get("name", ""), args, transcript)
        print(f"[tool] {fn.get('name')} args={json.dumps(args)} -> {result}", flush=True)
        if result:
            parts.append(result)
    return " ".join(parts)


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


class KarenHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write(f"[{self.address_string()}] " + (fmt % args) + "\n")
        sys.stdout.flush()

    def _send_no_cache_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")

    def _send_json(self, payload, code=200):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self._send_no_cache_headers()
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0 or length > 4096:
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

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
        if req_path == "/api/state":
            sweep_and_persist()
            self._send_json({"ok": True, "state": public_state()})
            return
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
        req_path = self.path.split("?", 1)[0]
        if req_path != "/api/voice" and not req_path.startswith("/api/test/"):
            self.send_error(404, "Not Found")
            return
        if req_path == "/api/test/timer":
            body = self._read_json_body()
            if body is None:
                self._send_json({"ok": False, "error": "invalid body"}, 400)
                return
            result = execute_tool("start_timer", body)
            self._send_json({"ok": True, "result": result, "state": public_state()})
            return
        if req_path == "/api/test/ask":
            body = self._read_json_body()
            text = (body or {}).get("text", "")
            if not text:
                self._send_json({"ok": False, "error": "missing text"}, 400)
                return
            try:
                reply = ask_ollama(text)
            except Exception as exc:
                self.log_message("ASK ERROR: %s", exc)
                self._send_json({"ok": False, "error": str(exc)}, 200)
                return
            sweep_and_persist()
            self._send_json({"ok": True, "reply": reply, "state": public_state()})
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

        self._send_json({
            "ok": error is None,
            "bytes": len(raw),
            "transcript": transcript,
            "reply": reply,
            "error": error,
        })


def main():
    WEB_ROOT.mkdir(parents=True, exist_ok=True)
    load_state()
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
