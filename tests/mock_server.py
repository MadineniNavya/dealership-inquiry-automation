"""Local mock dealership websites for end-to-end tests.

Each folder under tests/fixtures/sites/ is one fake dealership with its own
structure. ``site.json`` declares routes, VDP URL patterns, and how the lead
endpoint responds. Every POST to the lead endpoint is recorded so tests can
assert that exactly one submission happened.

Run standalone to browse the sites manually:
    python tests/mock_server.py
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SITES_DIR = Path(__file__).resolve().parent / "fixtures" / "sites"


class MockSite:
    def __init__(self, name: str) -> None:
        self.name = name
        self.root = SITES_DIR / name
        self.config = json.loads((self.root / "site.json").read_text())
        self.vehicles = {v["vin"]: v for v in self.config.get("vehicles", [])}
        self.lead_posts: list[dict] = []
        self.server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self.server
        return f"http://127.0.0.1:{self.server.server_address[1]}/"

    def render(self, filename: str, vin: str | None = None) -> bytes:
        html = (self.root / filename).read_text(encoding="utf-8")
        v = self.vehicles.get(vin or "", {})
        for key in ("vin", "year", "make", "model", "trim", "stock", "price"):
            html = html.replace("{{" + key.upper() + "}}", str(v.get(key, "")))
        return html.encode("utf-8")

    def resolve(self, path: str) -> tuple[str, str | None] | None:
        routes = self.config.get("routes", {})
        if path in routes:
            return routes[path], None
        for pat in self.config.get("vdp_patterns", []):
            m = re.match(pat["regex"], path)
            if m and m.group("vin").upper() in self.vehicles:
                return pat["file"], m.group("vin").upper()
        candidate = self.root / path.lstrip("/")
        if path != "/" and candidate.is_file():
            return path.lstrip("/"), None
        return None

    def start(self) -> "MockSite":
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep test output quiet
                pass

            def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8", headers: dict | None = None):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parts = urlsplit(self.path)
                hit = site.resolve(parts.path)
                if not hit:
                    self._send(404, b"<h1>Not found</h1>")
                    return
                filename, vin = hit
                if vin is None:
                    vin = (parse_qs(parts.query).get("vin") or [None])[0]
                ctype = "text/html; charset=utf-8"
                if filename.endswith(".js"):
                    ctype = "application/javascript"
                self._send(200, site.render(filename, vin), ctype)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8", "replace")
                path = urlsplit(self.path).path
                if path != site.config.get("lead_endpoint", "/api/lead"):
                    self._send(404, b"{}", "application/json")
                    return
                ctype = self.headers.get("Content-Type", "")
                data = json.loads(raw) if "json" in ctype else {k: v[0] for k, v in parse_qs(raw).items()}
                site.lead_posts.append(data)
                resp = site.config["lead_response"]
                if resp.get("redirect"):
                    self._send(303, b"", headers={"Location": resp["redirect"]})
                    return
                self._send(resp.get("status", 200), resp.get("body", "").encode(), resp.get("content_type", "application/json"))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()


def all_site_names() -> list[str]:
    return sorted(p.name for p in SITES_DIR.iterdir() if (p / "site.json").is_file())


if __name__ == "__main__":
    import time

    running = [MockSite(n).start() for n in all_site_names()]
    for s in running:
        print(f"{s.name:10s} {s.url}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        for s in running:
            s.stop()
