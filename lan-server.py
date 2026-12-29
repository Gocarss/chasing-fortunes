#!/usr/bin/env python3
"""Chasing Fortunes LAN server: play over the same Wi-Fi, no internet needed.

Put this file next to index.html (and the avatars folder), then run:
    python lan-server.py
Everyone on the same Wi-Fi opens the address it prints. Stop with Ctrl+C.
"""
import json
import os
import queue
import re
import socket
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
TIMEOUT = 30  # seconds of silence before a player counts as gone

rooms = {}  # room code -> {player id: {"host", "q", "p", "seen"}}
lock = threading.Lock()


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # sends nothing, only picks the network card
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def targets(members, sender):
    """The host talks to everyone; guests talk only to the host."""
    from_host = members[sender]["host"]
    return [m for i, m in members.items() if i != sender and (from_host or m["host"])]


def drop(room, pid):
    """Remove a player and tell the others. Call with the lock held."""
    members = rooms.get(room, {})
    if pid not in members:
        return
    for m in targets(members, pid):
        m["q"].put({"gone": pid})
    members.pop(pid)["q"].put(None)
    if not members:
        rooms.pop(room, None)


def reaper():
    while True:
        time.sleep(3)
        with lock:
            old = time.time() - TIMEOUT
            for room, members in list(rooms.items()):
                for pid, m in list(members.items()):
                    if m["seen"] < old:
                        drop(room, pid)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def log_message(self, *args):
        pass

    def reply(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/lan/ping":
            return self.reply({"lan": 1, "url": f"http://{lan_ip()}:{PORT}/"})
        if url.path == "/lan/rooms":
            with lock:
                found = []
                for room, members in rooms.items():
                    for m in members.values():
                        s = m["p"].get("s") or {}
                        if m["host"] and s.get("g") == 0:  # lobby open, not started
                            found.append({"code": room[2:], "name": s["list"][0][0],
                                          "players": len(s["list"]), "max": s["n"]})
            return self.reply(found)
        if url.path == "/lan/events":
            return self.events(query)
        # Only hand out the game itself, not everything else in this folder.
        if url.path in ("/", "/index.html") or re.fullmatch(r"/avatars/\d\.webp", url.path):
            return super().do_GET()
        self.send_error(404)

    def events(self, query):
        room, pid = query.get("room", ""), query.get("id", "")
        host = query.get("host") == "1"
        if not re.fullmatch(r"r-[a-z0-9]{4}", room) or not re.fullmatch(r"[\w-]{3,40}", pid):
            return self.send_error(400)
        me = {"host": host, "q": queue.Queue(), "p": {}, "seen": time.time()}
        with lock:
            members = rooms.setdefault(room, {})
            if host and any(m["host"] and i != pid for i, m in members.items()):
                return self.send_error(409)
            if pid in members:  # same player reconnecting
                me["p"] = members[pid]["p"]
                members[pid]["q"].put(None)
            members[pid] = me
            for i, m in members.items():  # catch up on what the others last said
                if i != pid and (host or m["host"]) and m["p"]:
                    me["q"].put({"from": i, "p": m["p"]})
            if me["p"]:
                for m in targets(members, pid):
                    m["q"].put({"from": pid, "p": me["p"]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(b"retry: 1500\n\n")
            while True:
                try:
                    item = me["q"].get(timeout=5)
                except queue.Empty:
                    item = {"hb": 1}
                if item is None:
                    break
                self.wfile.write(f"data: {json.dumps(item)}\n\n".encode())
                self.wfile.flush()
        except OSError:
            pass  # the browser went away; the reaper cleans up if it never returns

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 1_000_000:
                return self.send_error(413)
            d = json.loads(self.rfile.read(size))
            room, pid = d["room"], d["id"]
            with lock:
                members = rooms.get(room, {})
                if pid not in members:
                    return self.reply({"ok": 0}, 410)
                me = members[pid]
                me["seen"] = time.time()
                if d.get("leave"):
                    drop(room, pid)
                elif isinstance(d.get("p"), dict):
                    me["p"] = d["p"]
                    for m in targets(members, pid):
                        m["q"].put({"from": pid, "p": me["p"]})
        except (ValueError, KeyError, TypeError):
            return self.send_error(400)
        self.reply({"ok": 1})


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    threading.Thread(target=reaper, daemon=True).start()
    print("Chasing Fortunes LAN server is running.")
    print(f"Everyone on the same Wi-Fi opens:  http://{lan_ip()}:{PORT}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
