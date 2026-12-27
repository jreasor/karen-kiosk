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
PANEL_HOLD_S = {"time": 180, "weather": 180, "shopping": 15, "shopping_confirm": 30}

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
_state = {"timers": [], "weather": {}, "headlines": [], "shopping": {}, "panel": {}}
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
    # Old fire events don't need to reach clients: the page alarms only on
    # fires from the last 2 min, so stop shipping anything older than 10.
    fired = [f for f in fired if cur - f["fired_ms"] <= 600000]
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
        "panel": _active_panel(),
    }


def _set_panel(kind, fields, hold_s):
    # Burn-in-safe display: panels auto-expire and the client pulses them;
    # nothing big or static is ever on screen.
    set_ms = now_ms()
    panel = {"kind": kind, "set_ms": set_ms, "until_ms": set_ms + int(hold_s * 1000)}
    panel.update(fields)
    with _state_lock:
        _state["panel"] = panel
        persist_state()


def _active_panel():
    panel = _state.get("panel") or {}
    if panel.get("until_ms", 0) > now_ms():
        return dict(panel)
    return {}


def _weather_icon(text):
    t = (text or "").lower()
    if "clear" in t or "sunny" in t:
        return "sun"
    if "partly" in t:
        return "partly"
    if "fog" in t or "haze" in t or "mist" in t:
        return "fog"
    if "snow" in t or "sleet" in t:
        return "snow"
    if "thunder" in t or "storm" in t:
        return "storm"
    if "rain" in t or "drizzle" in t or "shower" in t:
        return "rain"
    return "cloud"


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


def _poll_shopping_job(opid, last_op, item, action):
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
    ok = status.startswith("removed:") and not status.startswith("removed:0")
    _set_panel("shopping", {
        "action": action,
        "item": item,
        "ok": ok,
        "pending": False,
        "status": status,
    }, PANEL_HOLD_S["shopping"])


def shopping_update(action, item):
    last_op = f"{action}:{item}"
    if not REMINDERS_URL:
        with _state_lock:
            _state["shopping"] = {"status": "bridge_offline", "last_op": last_op}
            persist_state()
        _set_panel("shopping", {"action": action, "item": item, "ok": False,
                                "pending": False, "status": "bridge_offline"}, PANEL_HOLD_S["shopping"])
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
            _set_panel("shopping", {"action": action, "item": item, "ok": True,
                                    "pending": True, "status": "queued"}, PANEL_HOLD_S["shopping"])
            threading.Thread(target=_poll_shopping_job, args=(opid, last_op, item, action), daemon=True).start()
            return f"Removing {item} from the shopping list."
        with _state_lock:
            _state["shopping"] = {"status": "ok", "last_op": last_op, "list": body}
            persist_state()
        _set_panel("shopping", {"action": action, "item": item, "ok": True,
                                "pending": False, "status": "ok"}, PANEL_HOLD_S["shopping"])
        return f"Added {item} to the shopping list." if action == "add" else f"Removed {item} from the shopping list."
    except Exception as exc:
        with _state_lock:
            _state["shopping"] = {"status": f"error:{exc}"[:80], "last_op": last_op}
            persist_state()
        _set_panel("shopping", {"action": action, "item": item, "ok": False,
                                "pending": False, "status": "error"}, PANEL_HOLD_S["shopping"])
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
        else:
            # Joey's list convention: each word starts with a capital letter.
            label = " ".join(w[:1].upper() + w[1:] for w in label.split())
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
            matched = [t["name"] for t in timers if t["name"].lower() == label]
            timers[:] = [t for t in timers if t["name"].lower() != label]
            persist_state()
            removed = before - len(timers)
        if removed:
            return f"Timer {matched[0] if matched else label} cancelled."
        return f"There is no {label} timer running."
    if name == "get_time":
        now_txt = time.strftime("%I:%M %p").lstrip("0")
        _set_panel("time", {
            "h": time.strftime("%I").lstrip("0"),
            "m": time.strftime("%M"),
            "ap": time.strftime("%p"),
        }, PANEL_HOLD_S["time"])
        return "It is " + now_txt + "."
    if name == "get_weather":
        try:
            record = weather_now()
        except Exception:
            return "I could not fetch weather right now."
        temp = int(round(record["temp_f"]))
        text = record.get("text", "")
        _set_panel("weather", {
            "temp_f": temp,
            "text": text,
            "icon": _weather_icon(text),
        }, PANEL_HOLD_S["weather"])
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
        action = str(args.get("action", "add"))[:64]
        item = str(args.get("item", ""))[:64]
        if action == "remove":
            return _arm_remove_confirm(item)
        return shopping_update(action, item)
    return f"I do not have a tool called {name}."


# Deterministic command layer. The 3B router misfires on some phrasings
# (observed: a shopping add fell through to the chat model, which then
# *claimed* the item was added — nothing reached the bridge). Imperative
# commands must never depend on the router: match them locally, run the real
# tool, and only fall to the LLM for unstructured requests.
_SHOP_ADD_RE = re.compile(
    r"\b(?:add|put|buy)\s+(?:some\s+|the\s+|a\s+|an\s+)?"
    r"([A-Za-z0-9][A-Za-z0-9' \-]{0,60})\s+"
    r"(?:to|on|in|into|onto)\s+"
    r"(?:(?:the|my|our|your|santa's|mom's|dad's)\s+)?"
    r"(?:shopping\s+|grocery\s+)?list\b", re.I)
_SHOP_REMOVE_RE = re.compile(
    r"\b(?:remove|delete|take|drop|cross|erase|scratch)\s+"
    r"(?:the\s+|some\s+|a\s+|an\s+)?"
    r"([A-Za-z0-9][A-Za-z0-9' \-]{0,60})\s+"
    r"(?:from|off|out\s+of)\s+"
    r"(?:(?:the|my|our|your|mom's|dad's)\s+)?"
    r"(?:shopping\s+|grocery\s+)?list\b", re.I)
_TIMER_SET_RE = re.compile(
    r"\b(?:set|start|create|begin)\s+"
    r"(?:a\s+|an\s+|the\s+|up\s+|another\s+)?"
    r"(?:\d+(?:\.\d+)?\s+)?"  # "set a 5 second timer" -- digits are the
                              # duration, never a name; server skips them
    r"([a-z]+(?:\s+[a-z]+){0,3}\s+)?(?:timer|countdown)\b", re.I)
# "set a timer for 20 minutes" -- timer before the duration; the trailing
# digits are skipped, extract_duration_seconds() reads them from the
# transcript and overrides whatever seconds the model passes.
_TIMER_SET_FOR_RE = re.compile(
    r"\b(?:set|start|create|begin)\s+"
    r"(?:a\s+|an\s+|the\s+)?(?:timer|countdown)\b\s+for\s+", re.I)
_TIMER_CANCEL_RE = re.compile(
    r"\b(?:cancel|stop|clear|kill|remove)\s+"
    r"(?:the\s+|my\s+|a\s+)?"
    r"(?:([a-z]+(?:\s+[a-z]+){0,3})\s+)?timers?\b", re.I)
_TIME_RES = (
    re.compile(r"\bwhat(?:'s|s|is)?\s+the\s+time\b", re.I),
    re.compile(r"\bwhat(?:'s|s)?\s+the\s+current\s+time\b", re.I),
    re.compile(r"\bwhat\s+time\s+is\s+it\b", re.I),
    re.compile(r"\btell\s+me\s+the\s+time\b", re.I),
    re.compile(r"\bcurrent\s+time\b", re.I),
)
_WEATHER_RES = (
    re.compile(r"\bweather\b", re.I),
    re.compile(r"\bforecast\b", re.I),
    re.compile(r"\btemperature\b", re.I),
    re.compile(r"\bhow\s+(?:cold|hot|warm|humid|rainy|sunny|windy|muggy)\s+(?:is\s+it|outside)", re.I),
    re.compile(r"\bis\s+it\s+(?:cold|hot|raining|snowing|sunny|rainy|foggy|warm)\s+(?:outside|out|today|there)\b", re.I),
)
_HEADLINE_RES = (
    re.compile(r"\bheadlines?\b", re.I),
    re.compile(r"\b(?:top|latest|current)\s+news\b", re.I),
)
_QUESTION_PREFIX_RE = re.compile(r"\b(?:did|didn't|did not|have you|has it|is it)\b", re.I)

# Knowledge-question detector. The 3B router misfires the NEAREST tool on
# unknown intents (observed over and over: any general-knowledge question
# -> get_headlines -> "Top headlines: ..."). Questions below must skip the
# router and go straight to the chat model. Turns that mention a tool's
# nouns are EXCLUDED ("what's on my shopping list", "how much time left?"):
# they stay on the router path until real query tools exist, because the
# chat model cannot see live state and would improvise an answer.
_KNOWLEDGE_RES = (
    re.compile(r"\bwho\s+(?:is|was|were|are|invented|wrote|won|made|said)\b", re.I),
    re.compile(r"\bwhat\s+(?:is|are|was|were|did|do|does)\b", re.I),
    re.compile(r"\bhow\s+(?:do|does|did|can|far|big|small|old|long|many|much|fast|tall|deep|high|wet|dry)\b", re.I),
    re.compile(r"\bwhy\s+(?:is|are|do|does|did|was|were|the)\b", re.I),
    re.compile(r"\bwhen\s+(?:is|was|are|were|did|do|does)\b", re.I),
    re.compile(r"\bwhere\s+(?:is|was|are|were|did)\b", re.I),
    re.compile(r"\btell\s+me\s+about\b", re.I),
    re.compile(r"\b(?:explain|describe|define|translate)\b", re.I),
    re.compile(r"\bmeaning\s+of\b", re.I),
)
_TOOL_NOUN_RE = re.compile(
    r"\b(?:shopping|grocery|timers?|weather|forecast|temperature|news|headlines?|clock|the\s+time)\b", re.I)


def _is_knowledge_question(transcript):
    t = (transcript or "").lower()
    for rx in _KNOWLEDGE_RES:
        if rx.search(t):
            return _TOOL_NOUN_RE.search(t) is None
    return False

# Remove-confirmation gate: whisper misheard "cereal"<->"serial" both
# directions in one bench session and a misfired remove deleted real
# reminders. Removes never leave without an explicit yes.
_CONFIRM_WINDOW_S = 30
_YES_RE = re.compile(
    r"\b(?:yes|yeah|yep|yup|sure|please|go ahead|do it|confirm|ok|okay|correct)\b", re.I)
_NO_RE = re.compile(
    r"\b(?:no|nope|nah|cancel|stop|never\s*mind|leave it|forget it|negative|abort)\b", re.I)
_PENDING_REMOVE = None  # {"item": str, "expires_ms": int}


def _det_intent_kind(t):
    # Detect the intent class WITHOUT executing anything (the real handlers
    # run once in _deterministic_intent after the confirm gate). Only
    # MUTATING classes must not re-fire on question forms; read-only
    # classes bypass the guard ("what time is it" trips the "is it"
    # opener and must still supersede a pending confirm).
    question = bool(_QUESTION_PREFIX_RE.search(t))
    if _SHOP_ADD_RE.search(t):
        return None if question else "shop_add"
    if _SHOP_REMOVE_RE.search(t):
        return None if question else "shop_remove"
    if _TIMER_SET_RE.search(t) or _TIMER_SET_FOR_RE.search(t):
        return None if question else "timer_set"
    if _TIMER_CANCEL_RE.search(t):
        return None if question else "timer_cancel"
    for rx in _TIME_RES:
        if rx.search(t):
            return "time"
    for rx in _WEATHER_RES:
        if rx.search(t):
            return "weather"
    for rx in _HEADLINE_RES:
        if rx.search(t):
            return "headlines"
    return None


def _arm_remove_confirm(item):
    global _PENDING_REMOVE
    _PENDING_REMOVE = {"item": item, "expires_ms": now_ms() + _CONFIRM_WINDOW_S * 1000}
    _set_panel("shopping", {
        "action": "remove", "item": item, "ok": True,
        "pending": True, "confirm": True, "status": "confirm",
    }, PANEL_HOLD_S["shopping_confirm"])
    return f"Remove {item} from the shopping list?"


def _pending_remove_gate(transcript):
    # Runs before the deterministic layer in ask_ollama. Returns a spoken
    # reply when this turn resolves the armed remove, else None to continue
    # the normal flow. A fresh imperative supersedes the gate (new remove
    # target re-arms; anything else drops it silently); unrelated speech
    # keeps the gate armed until it expires. Bare yes/no with nothing
    # armed never reaches the router (the 3B misroutes bare affirmations
    # into tool calls).
    global _PENDING_REMOVE
    pend = _PENDING_REMOVE
    if pend and now_ms() >= pend["expires_ms"]:
        _PENDING_REMOVE = None
        pend = None
    t = " " + re.sub(r"[,.!]", " ", (transcript or "").strip()) + " "
    if not pend:
        if (_YES_RE.search(t) or _NO_RE.search(t)) and not _det_intent_kind(t):
            return "Nothing to confirm."
        return None
    kind = _det_intent_kind(t)
    if kind == "shop_remove":
        item = _SHOP_REMOVE_RE.search(t).group(1).strip()
        if 2 <= len(item) <= 64:
            return _arm_remove_confirm(item)
        _PENDING_REMOVE = None
        return None
    if kind:
        _PENDING_REMOVE = None
        return None
    if _NO_RE.search(t):
        _PENDING_REMOVE = None
        return "Cancelled."
    if _YES_RE.search(t):
        _PENDING_REMOVE = None
        return shopping_update("remove", pend["item"])
    return None


def _deterministic_intent(transcript):
    # Return a spoken reply when the transcript is an imperative that maps
    # cleanly onto a tool, else None (fall through to the LLM path).
    t = " " + re.sub(r"[,.!]", " ", (transcript or "").strip()) + " "
    # Question openers ("did you add X") must not re-fire MUTATING tools;
    # read-only tools are safe to answer deterministically either way.
    question = bool(_QUESTION_PREFIX_RE.search(t))
    m = _SHOP_ADD_RE.search(t)
    if m and not question:
        item = m.group(1).strip()
        if 2 <= len(item) <= 64:
            return shopping_update("add", item)
    m = _SHOP_REMOVE_RE.search(t)
    if m and not question:
        item = m.group(1).strip()
        if 2 <= len(item) <= 64:
            return _arm_remove_confirm(item)
    m = _TIMER_SET_RE.search(t) or _TIMER_SET_FOR_RE.search(t)
    if m and not question:
        label = (m.group(1) if m.groups() else "") or ""
        words = label.split()
        # "2 hour study timer" captures "hour study" -- drop the leading
        # unit words, the extractor already read the duration.
        while words and words[0] in _UNIT_WORDS:
            words.pop(0)
        label = " ".join(words)
        if label in _UNIT_WORDS:
            label = ""
        return execute_tool("start_timer", {"name": label}, transcript)
    m = _TIMER_CANCEL_RE.search(t)
    if m and not question:
        if re.search(r"\ball\s+timers?\b", t):
            with _state_lock:
                timers = _state.setdefault("timers", [])
                n = len(timers)
                timers[:] = []
                persist_state()
            return "All timers cancelled." if n else "No timers are running."
        label = (m.group(1) or "").strip()
        if label and label not in _UNIT_WORDS:
            return execute_tool("cancel_timer", {"name": label}, transcript)
        with _state_lock:
            timers = _state.setdefault("timers", [])
            if len(timers) == 1:
                return execute_tool("cancel_timer", {"name": timers[0]["name"]}, transcript)
        return None
    for rx in _TIME_RES:
        if rx.search(t):
            return execute_tool("get_time", {}, transcript)
    for rx in _WEATHER_RES:
        if rx.search(t):
            return execute_tool("get_weather", {}, transcript)
    for rx in _HEADLINE_RES:
        if rx.search(t):
            return execute_tool("get_headlines", {}, transcript)
    return None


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


def _chat_fallback(msgs):
    body = _chat(msgs, model=CHAT_MODEL, with_tools=False)
    text = ((body.get("message") or {}).get("content") or "").strip()
    print(f"[ask] chat_fallback content_len={len(text)}", flush=True)
    return text or "Sorry, I did not catch that. Please try again."


def ask_ollama(transcript):
    # Deterministic imperative layer runs before any model: the 3B router
    # misfires on some phrasings and the chat fallback then improvised a
    # false "added" confirmation. Only unstructured turns reach the models.
    gated = _pending_remove_gate(transcript)
    if gated:
        print(f"[ask] confirm-gate -> {gated[:72]}", flush=True)
        return gated
    det = _deterministic_intent(transcript)
    if det:
        print(f"[ask] deterministic -> {det[:72]}", flush=True)
        return det
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": transcript}]
    # Knowledge questions bypass the router entirely: llama3.2:3b fires the
    # nearest tool (get_headlines) on unknown intents, so "who wrote Hamlet"
    # came back as NPR's top news.
    if _is_knowledge_question(transcript):
        print(f"[ask] knowledge -> {CHAT_MODEL}", flush=True)
        return _chat_fallback(msgs)
    # One model round: route to tools, then speak deterministic confirmations.
    # llama3.2:3b routes tools but its freeform text is unreliable (schema-JSON
    # junk, misrouted tool calls on greetings), so any turn with no tool call
    # falls through to the chat model for freeform speech.
    body = _chat(msgs)
    msg = body.get("message") or {}
    tool_calls = msg.get("tool_calls") or []
    print(f"[ask] tool_calls={len(tool_calls)} content_len={len(msg.get('content', ''))}", flush=True)
    if not tool_calls:
        return _chat_fallback(msgs)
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
