"""A local fake HTTP server standing in for Plex, Jellyfin, Emby and a webhook receiver.

It records every request (method, path, query, headers, JSON body) so tests can assert
the exact refresh calls. Endpoints follow the servers' public API docs; nothing here was
checked against a real server (not live-verified).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

PLEX_TOKEN = "plex-token-123"
JF_KEY = "jf-key-456"
EMBY_KEY = "emby-key-789"


class FakePostServer:
    def __init__(self, plex_sections: list[tuple[str, str]] | None = None) -> None:
        self.requests: list[dict] = []
        self.plex_sections = plex_sections or []
        self.fail_webhook = False
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _reply(self, code: int, body: dict | None = None) -> None:
                data = json.dumps(body or {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _html(self) -> None:
                data = b"<html><body>Some other web page</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _record(self) -> dict:
                u = urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw.decode(errors="replace")
                rec = {"method": self.command, "path": u.path,
                       "query": {k: v[0] for k, v in parse_qs(u.query).items()},
                       "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body}
                with outer._lock:
                    outer.requests.append(rec)
                return rec

            def do_GET(self):  # noqa: N802
                r = self._record()
                p, h = r["path"], r["headers"]
                if p.startswith("/html"):  # an address that is some other web page
                    return self._html()
                if p.startswith("/library/sections"):
                    if h.get("x-plex-token") != PLEX_TOKEN:
                        return self._reply(401)
                    if p == "/library/sections":
                        return self._reply(200, {"MediaContainer": {"Directory": [
                            {"key": k, "title": f"Lib {k}", "Location": [{"path": loc}]}
                            for k, loc in outer.plex_sections]}})
                    return self._reply(200)
                if p in ("/System/Info", "/emby/System/Info"):
                    ok = (p == "/System/Info" and f'Token="{JF_KEY}"' in h.get("authorization", "")) or \
                         (p == "/emby/System/Info" and h.get("x-emby-token") == EMBY_KEY)
                    return self._reply(200, {"ServerName": "fake"}) if ok else self._reply(401)
                return self._reply(404)

            def do_POST(self):  # noqa: N802
                r = self._record()
                p, h = r["path"], r["headers"]
                if p.startswith("/html"):
                    return self._html()
                if p == "/Library/Media/Updated":
                    return self._reply(204 if f'Token="{JF_KEY}"' in h.get("authorization", "") else 401)
                if p == "/emby/Library/Media/Updated":
                    return self._reply(204 if h.get("x-emby-token") == EMBY_KEY else 401)
                if p == "/hook":
                    return self._reply(500 if outer.fail_webhook else 200)
                return self._reply(404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> FakePostServer:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def find(self, method: str, path: str) -> list[dict]:
        with self._lock:
            return [r for r in self.requests if r["method"] == method and r["path"] == path]
