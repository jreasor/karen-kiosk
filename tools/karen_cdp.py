#!/usr/bin/env python3
"""Raw CDP Runtime.evaluate against the Karen WebView debug socket.

Usage: python3 karen_cdp.py '<js expression>'
Connects to 127.0.0.1:9333 (adb forward tcp:9333 localabstract:webview_devtools_remote_<pid>).
Prints the JSON result value of Runtime.evaluate.
"""
import base64
import http.client
import json
import os
import socket
import struct
import sys

HOST, PORT = "127.0.0.1", 9333


def recv_exact(s, n):
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return buf


def recv_ws(s):
    header = recv_exact(s, 2)
    n = header[1] & 0x7F
    if n == 126:
        n = struct.unpack(">H", recv_exact(s, 2))[0]
    elif n == 127:
        n = struct.unpack(">Q", recv_exact(s, 8))[0]
    payload = recv_exact(s, n)
    return json.loads(payload.decode())


def send_ws(s, text):
    data = text.encode()
    mask = os.urandom(4)
    hdr = b"\x81"
    n = len(data)
    if n < 126:
        hdr += bytes([0x80 | n])
    elif n < 65536:
        hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    s.sendall(hdr + mask + masked)


def main():
    expr = sys.argv[1]
    conn = http.client.HTTPConnection(HOST, PORT)
    conn.request("GET", "/json")
    pages = json.loads(conn.getresponse().read())
    page = pages[0]
    ws_url = page["webSocketDebuggerUrl"]
    rest = ws_url.split("ws://")[1]
    _, path = rest.split("/", 1)
    s = socket.create_connection((HOST, PORT))
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        "GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\n"
        "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n" % (path, rest.split("/")[0], key)
    )
    s.sendall(req.encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        resp += s.recv(4096)
    send_ws(s, json.dumps({
        "id": 1,
        "method": "Runtime.evaluate",
        "params": {"expression": expr, "returnByValue": True},
    }))
    for _ in range(20):
        msg = recv_ws(s)
        if msg.get("id") == 1:
            result = msg.get("result", {}).get("result", {})
            print(result.get("value"))
            return
        if "error" in msg:
            print("CDP ERROR:", json.dumps(msg["error"]))
            return


if __name__ == "__main__":
    main()
