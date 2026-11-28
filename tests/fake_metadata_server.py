"""A local HTTP stand-in for TMDB and TVmaze, answering from tests/fakeworld.py.

Used by tools/check_phase3.sh so the live-server step runs the app's real scheduler, cache
and HTTP client against something that answers, with no internet. Synthetic data (real
titles, years and IDs; made-up episode lists), not live-verified.

    python tests/fake_metadata_server.py PORT_FILE

Binds 127.0.0.1 on a free port, writes the port to PORT_FILE, then serves until killed.
Point the app at it with
    MEDIAMASTER_TMDB_BASE_URL=http://127.0.0.1:PORT/tmdb/3
    MEDIAMASTER_TVMAZE_BASE_URL=http://127.0.0.1:PORT/tvmaze
Every request path is appended to PORT_FILE + ".calls", one per line.

    python tests/fake_metadata_server.py PORT_FILE --scale

also knows "Huge Show" (2001), the scale fixture's series of 1,000 episodes in 20 seasons
(tools/make_fixtures.py --scale), for the Phase 6 UI acceptance check.
"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakeworld import Series, load_world  # noqa: E402

WORLD = load_world()
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    calls_file: Path

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        u = urlsplit(self.path)
        params = dict(parse_qsl(u.query))
        with LOCK:
            with self.calls_file.open("a") as fh:
                fh.write(u.path + "\n")
            if u.path.startswith("/tmdb/3/"):
                status, body = WORLD._tmdb(u.path.removeprefix("/tmdb/3"), params)
            elif u.path.startswith("/tvmaze/"):
                status, body = WORLD._tvmaze(u.path.removeprefix("/tvmaze"), params)
            else:
                status, body = 404, {}
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:  # quiet
        pass


def main() -> None:
    port_file = Path(sys.argv[1])
    if "--scale" in sys.argv[2:]:
        WORLD.series[990001] = Series(990001, "Huge Show", 2001, {n: 50 for n in range(1, 21)},
                                      tvmaze=990001)
    Handler.calls_file = port_file.with_name(port_file.name + ".calls")
    Handler.calls_file.write_text("")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port_file.write_text(str(srv.server_address[1]))
    srv.serve_forever()


if __name__ == "__main__":
    main()
