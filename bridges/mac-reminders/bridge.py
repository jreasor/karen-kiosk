#!/usr/bin/env python3
"""Karen kiosk -> Apple Reminders (iCloud) HTTP bridge.

POST /update {"action": "add"|"remove", "item": "...", "list": "Shopping"}
GET  /health -> {"ok": true}
GET  /result/<opid> -> {"ok": true, "status": "queued|removed:N|not_found"}

Security model:
- binds 127.0.0.1 ONLY (no direct network exposure; Tailscale Serve fronts
  HTTPS on the tailnet); requires X-Karen-Token on every request
- token lives at the path in KAREN_BRIDGE_TOKEN_FILE (default
  ~/Library/karen-bridge-token, mode 600); read per-request so rotation
  takes effect without a restart

macOS-only (osascript). Run as a launchd LaunchAgent so it starts at login
and stays up; see com.valis.karen-reminders-bridge.plist.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
import time
import subprocess
import threading

PORT = int(os.environ.get("KAREN_BRIDGE_PORT", "8787"))
LIST_NAME = os.environ.get("KAREN_BRIDGE_LIST", "Shopping")
BIND_HOST = os.environ.get("KAREN_BRIDGE_BIND", "127.0.0.1")
TOKEN_FILE = os.environ.get("KAREN_BRIDGE_TOKEN_FILE", os.path.expanduser("~/Library/karen-bridge-token"))


def current_token():
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as fh:
            token = fh.read().strip()
        return token or None
    except OSError:
        return None


def token_ok(req_token):
    expected = current_token()
    if not expected:
        return False
    return hmac.compare_digest(req_token or "", expected)

# The Shopping list has hundreds of iCloud-synced reminders; an AppleScript
# whose-clause scan over it took ~58 s in practice. Removals run as queued
# background jobs so callers never block on the scan.
_JOBS = {}
_JOBS_LOCK = threading.Lock()
_JOB_SEQ = [0]


def _worker_remove(opid, item):
    # AppleScript exceptions (the "Can't make {reminder id ...}" class) hit
    # when the matched reminder is freshly created and not yet materialized
    # by iCloud sync. Retry those; "removed:0" (item genuinely absent) does
    # not deserve retries.
    attempts = 0
    status = None
    while attempts < 3:
        attempts += 1
        try:
            status = remove_item(item)
            break
        except Exception as exc:
            status = f"error:{str(exc)[:120]}"
            if attempts < 3:
                time.sleep(20)
    if status == "removed:0":
        status = "not_found"
    with _JOBS_LOCK:
        _JOBS[opid] = status


def _as_quote(text):
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


def run_osascript(script, timeout=20):
    out = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "osascript failed")
    return out.stdout.strip()


def list_exists():
    script = (
        f'tell application "Reminders"\n'
        f'    if (exists list "{_as_quote(LIST_NAME)}") then\n'
        f'        return "yes"\n'
        f'    else\n'
        f'        return "no"\n'
        f'    end if\n'
        f'end tell'
    )
    return run_osascript(script, timeout=60) == "yes"


def _firstcap(text):
    # Joey's list convention: each word starts with a capital letter.
    return " ".join(w[:1].upper() + w[1:] for w in str(text).split() if w)


def add_item(item):
    script = (
        f'tell application "Reminders" to tell list "{_as_quote(LIST_NAME)}" '
        f'to make new reminder with properties {{name:"{_as_quote(_firstcap(item))}"}}'
    )
    run_osascript(script, timeout=60)
    return "added"


def remove_item(item):
    # Single scan: materialize matches once, then delete per-reference inside
    # try (a bulk `delete matches` can choke on just-created, not-yet-
    # materialized reminders -- e.g. add/remove of the same item seconds
    # apart: "Can't make {reminder id ...} into type ..."). iCloud
    # materialization of the huge Shopping list measured ~58 s, so the
    # timeout must comfortably exceed it. Returns actual deletes; if the
    # scan matched n but nothing deleted, surface that as RuntimeError.
    script = (
        f'tell application "Reminders"\n'
        f'    set matches to (every reminder of list "{_as_quote(LIST_NAME)}" whose name is "{_as_quote(item)}")\n'
        f'    set n to count of matches\n'
        f'    set d to 0\n'
        f'    repeat with r in matches\n'
        f'        try\n'
        f'            delete contents of r\n'
        f'            set d to d + 1\n'
        f'        end try\n'
        f'    end repeat\n'
        f'    if n > 0 and d = 0 then error "matched " & n & " but deleted 0"\n'
        f'    return d\n'
        f'end tell'
    )
    removed = int(run_osascript(script, timeout=120) or "0")
    return f"removed:{removed}"


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def _authorized(self):
        if token_ok(self.headers.get("X-Karen-Token", "")):
            return True
        self._send_json({"ok": False, "error": "unauthorized"}, 401)
        return False

    def _send_json(self, payload, code=200):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        req_path = self.path.split("?", 1)[0]
        if not self._authorized():
            return
        if req_path == "/health":
            ok = False
            error = None
            try:
                ok = list_exists()
            except Exception as exc:
                error = str(exc)[:200]
            self._send_json({"ok": True, "list_ready": ok, "error": error})
            return
        if req_path.startswith("/result/"):
            opid = req_path[len("/result/"):].strip()[:32]
            with _JOBS_LOCK:
                status = _JOBS.get(opid)
            if status is None:
                self._send_json({"ok": False, "error": "unknown opid"}, 404)
            else:
                self._send_json({"ok": True, "opid": opid, "status": status})
            return
        self.send_error(404, "Not Found")

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/update":
            self.send_error(404, "Not Found")
            return
        if not self._authorized():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 2048:
            self._send_json({"ok": False, "error": "bad body"}, 400)
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json({"ok": False, "error": "bad json"}, 400)
            return
        action = body.get("action", "")
        item = str(body.get("item", "")).strip()[:64]
        list_name = body.get("list") or LIST_NAME
        if action not in ("add", "remove") or not item:
            self._send_json({"ok": False, "error": "need action add|remove and item"}, 400)
            return
        try:
            if not list_exists():
                self._send_json({"ok": False, "error": f"no list '{list_name}' in Reminders"}, 200)
                return
            if action == "add":
                status = add_item(item)
                print(f"add {item!r} -> {status}", flush=True)
                self._send_json({"ok": True, "status": status})
                return
            with _JOBS_LOCK:
                _JOB_SEQ[0] += 1
                opid = str(_JOB_SEQ[0])
                _JOBS[opid] = "pending"
                stale = [k for k in _JOBS if len(_JOBS) > 40 and k != opid]
                for k in stale:
                    del _JOBS[k]
            threading.Thread(target=_worker_remove, args=(opid, item), daemon=True).start()
            print(f"remove {item!r} queued as {opid}", flush=True)
            self._send_json({"ok": True, "status": "queued", "opid": opid})
            return
        except Exception as exc:
            print(f"ERROR {action} {item!r}: {exc}", flush=True)
            self._send_json({"ok": False, "error": str(exc)[:200]}, 200)


def main():
    server = ThreadingHTTPServer((BIND_HOST, PORT), BridgeHandler)
    print(f"karen-reminders-bridge on {BIND_HOST}:{PORT} (token required) list='{LIST_NAME}'", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
