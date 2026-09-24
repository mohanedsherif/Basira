"""
omi/app_server.py — Basira as an Omi app: chat tools for the Omi phone app.

Once the wearer installs a Basira app in Omi (External Integration capability,
manifest URL https://<tunnel>/.well-known/omi-tools.json), Omi's chat can:
    "What did I read today?"             → basira_search_memory
    "What have my glasses seen lately?"  → basira_recent_memory
    "Summarise my day from Basira"       → basira_today_log
    "What's in front of me right now?"   → basira_current_view
    "Tell me through my glasses: ..."    → basira_speak

Chat-tools protocol: Omi docs doc/developer/apps/ChatTools.mdx (Omi by Based
Hardware, MIT). Omi POSTs {uid, app_id, tool_name, ...params} and expects
{"result": str} or {"error": str}.

Security: stdlib HTTP server bound to localhost (a tunnel provides HTTPS);
requests for any uid other than OMI_UID are refused.
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..config import Config
from ..core.assistant import sample_rows
from ..core.memory import Memory

TOOLS = [
    {
        "name": "basira_recent_memory",
        "description": "Get what the user's Basira smart glasses saw, read, and were asked "
                       "recently. Use this when the user asks what they saw, where they were, "
                       "or what happened in the last minutes or hours.",
        "endpoint": "/tools/recent",
        "parameters": {"properties": {"minutes": {
            "type": "integer", "description": "How far back to look, in minutes (default 60)"}}},
        "auth_required": False,
        "status_message": "Checking Basira glasses memory...",
    },
    {
        "name": "basira_search_memory",
        "description": "Search the user's Basira smart glasses memory for a word or topic, "
                       "e.g. text they read, a place, an object or a person description. Use "
                       "this for questions like 'where did I see my keys' or 'what did the sign say'.",
        "endpoint": "/tools/search",
        "parameters": {"properties": {"query": {
            "type": "string", "description": "Words to search for"}}, "required": ["query"]},
        "auth_required": False,
        "status_message": "Searching Basira glasses memory...",
    },
    {
        "name": "basira_today_log",
        "description": "Get today's full log from the user's Basira smart glasses, to summarise "
                       "their day: places, people, things read, questions asked.",
        "endpoint": "/tools/today",
        "parameters": {"properties": {}},
        "auth_required": False,
        "status_message": "Reading today's Basira log...",
    },
    {
        "name": "basira_current_view",
        "description": "Get what the user's Basira smart glasses see right now: objects "
                       "detected with direction and distance, plus the latest scene note.",
        "endpoint": "/tools/current",
        "parameters": {"properties": {}},
        "auth_required": False,
        "status_message": "Looking through Basira glasses...",
    },
    {
        "name": "basira_speak",
        "description": "Speak a short message aloud to the user through their Basira smart "
                       "glasses. Use when the user or their caregiver asks to say or remind "
                       "something through the glasses.",
        "endpoint": "/tools/speak",
        "parameters": {"properties": {"message": {
            "type": "string", "description": "What to say, one or two short sentences"}},
            "required": ["message"]},
        "auth_required": False,
        "status_message": "Sending to Basira glasses...",
    },
]

MAX_RESULT_CHARS = 6000


class BasiraOmiApp:
    """Tool logic, independent of HTTP so it can be tested directly."""

    def __init__(self, memory, detector=None, voice=None, uid=None):
        self.memory   = memory
        self.detector = detector
        self.voice    = voice
        self.uid      = uid if uid is not None else os.environ.get("OMI_UID", "")
        self._routes  = {
            "/tools/recent":  self._recent,
            "/tools/search":  self._search,
            "/tools/today":   self._today,
            "/tools/current": self._current,
            "/tools/speak":   self._speak,
        }

    @staticmethod
    def manifest():
        return {"tools": TOOLS}

    def handle(self, path, payload):
        """Returns (http_status, json_body)."""
        route = self._routes.get(path)
        if route is None:
            return 404, {"error": "Unknown tool"}
        if not self.uid or payload.get("uid") != self.uid:
            return 403, {"error": "These Basira glasses are not linked to this Omi account."}
        try:
            return 200, {"result": route(payload)[:MAX_RESULT_CHARS]}
        except ValueError as e:
            return 400, {"error": str(e)}
        except Exception as e:
            print(f"[OmiApp] Tool error on {path}: {e}")
            return 500, {"error": "Basira glasses are temporarily unavailable. Try again later."}

    # ── Tools ──

    def _recent(self, p):
        minutes = int(p.get("minutes") or 60)
        rows = self.memory.since(time.time() - max(1, min(minutes, 24 * 60)) * 60)
        if not rows:
            return f"Basira glasses recorded nothing in the last {minutes} minutes."
        return Memory.format(sample_rows(rows, 80))

    def _search(self, p):
        query = str(p.get("query") or "").strip()
        if not query:
            raise ValueError("Missing required parameter: query")
        rows = self.memory.search(query)
        if not rows:
            return f"Basira glasses have no memory matching '{query}'."
        return Memory.format(list(reversed(rows)))

    def _today(self, _p):
        rows = self.memory.today()
        if not rows:
            return "Basira glasses have no memories from today yet."
        return Memory.format(sample_rows(rows, 150))

    def _current(self, _p):
        parts = []
        if self.detector:
            boxes = self.detector.get_boxes()
            if boxes:
                seen = []
                for b in boxes:
                    item = f"{b.get('color_en', '') + ' ' if b.get('color_en') else ''}{b['label']} {b['direction']}"
                    if b.get("dist"):
                        item += f" about {b['dist']} m away"
                    seen.append(item)
                parts.append("Detected now: " + "; ".join(seen) + ".")
            else:
                parts.append("No objects detected right now.")
        latest = [r for r in self.memory.recent(20) if r[1] in ("scene", "described")]
        if latest:
            ts, _kind, text, _objs = latest[-1]
            parts.append(f"Latest scene note ({int((time.time() - ts) // 60)} min ago): {text}")
        return " ".join(parts) or "Basira glasses have no view data yet."

    def _speak(self, p):
        message = str(p.get("message") or "").strip()
        if not message:
            raise ValueError("Missing required parameter: message")
        if not self.voice:
            raise ValueError("Speech is not available on the glasses.")
        message = message[:300]
        arabic = any("؀" <= ch <= "ۿ" for ch in message)
        self.voice.say_raw(message, Config.VOICE_AR if arabic else Config.VOICE_EN)
        self.memory.add("omi_message", message)
        return "Spoken to the user through their Basira glasses."


class OmiAppServer:
    def __init__(self, app, host=None, port=None):
        self.app    = app
        self.host   = Config.OMI_APP_HOST if host is None else host
        self.port   = Config.OMI_APP_PORT if port is None else port
        self.server = None

    @staticmethod
    def missing_requirements():
        return [] if os.environ.get("OMI_UID") else ["OMI_UID"]

    def start(self):
        app = self.app

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, body):
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path.split("?")[0] in ("/.well-known/omi-tools.json", "/"):
                    self._send(200, app.manifest())
                else:
                    self._send(404, {"error": "Not found"})

            def do_POST(self):
                try:
                    length = min(int(self.headers.get("Content-Length") or 0), 64 * 1024)
                    payload = json.loads(self.rfile.read(length) or b"{}")
                    if not isinstance(payload, dict):
                        raise ValueError
                except ValueError:
                    self._send(400, {"error": "Invalid JSON body"})
                    return
                self._send(*app.handle(self.path.split("?")[0], payload))

            def log_message(self, fmt, *args):
                print(f"[OmiApp] {self.address_string()} {fmt % args}")

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True, name="omi-app").start()
        print(f"[OmiApp] Chat tools on http://{self.host}:{self.port}/.well-known/omi-tools.json")

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
