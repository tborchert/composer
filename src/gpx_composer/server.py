"""Local web viewer/player for the score being worked on.

    uv run gpx serve [work/song | song.gpx] [--port 8765] [--open]

Serves a page (web/index.html) that renders and plays the score with
alphaTab, built in memory from the workspace (no .gpx is written). The page
polls /api/state and reloads when the workspace changes, and can show the
score as of any recorded step.

Routes:
    /                 the viewer page
    /api/state        what is being served: name, current step, history, version
    /score.gpx        current state as a .gpx; ?rev=REV for a recorded step
"""

from __future__ import annotations

import hashlib
import json
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .container import write_gpx
from .song import Song
from .workspace import Workspace, WorkspaceError, is_workspace


def latest_workspace(root: str | Path = "work") -> Path | None:
    """The most recently changed workspace under `root`."""
    root = Path(root)
    if not root.is_dir():
        return None
    candidates = [p for p in root.iterdir() if is_workspace(p)]
    if not candidates:
        return None
    return max(candidates, key=lambda p: (p / ".git" / "index").stat().st_mtime if (p / ".git" / "index").exists() else 0)


class ScoreSource:
    """A workspace or a plain .gpx file, with cached .gpx bytes per version."""

    def __init__(self, target: str | Path):
        self.path = Path(target)
        self.workspace = Workspace(self.path) if self.path.is_dir() else None
        if self.workspace is None and not self.path.is_file():
            raise FileNotFoundError(f"{self.path} is neither a workspace nor a file")
        self._cache: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def current_version(self) -> str:
        if self.workspace is None:
            return f"file-{self.path.stat().st_mtime_ns}"
        h = hashlib.sha1()
        for name, data in sorted(self.workspace.container_files().items()):
            h.update(name.encode())
            h.update(data)
        return h.hexdigest()[:12]

    def gpx(self, rev: str | None = None) -> bytes:
        """The score as .gpx bytes (compressed once per version, then cached)."""
        with self._lock:
            if self.workspace is None:
                key = self.current_version()
            elif rev is not None:
                key = "rev-" + self.workspace.resolve(rev)
            else:
                key = self.current_version()
            if key not in self._cache:
                if self.workspace is None:
                    self._cache[key] = self.path.read_bytes()
                else:
                    # normalise through Song so states written before a fix still load
                    song = Song(self.workspace.container_files(rev))
                    song._compact()
                    files = dict(song.files, **{"score.gpif": song._xml_bytes()})
                    self._cache[key] = write_gpx(files)
                while len(self._cache) > 20:
                    self._cache.pop(next(iter(self._cache)))
            return self._cache[key]

    def state(self) -> dict:
        version = self.current_version()
        out: dict = {"name": self.path.name, "path": str(self.path), "version": version}
        if self.workspace is None:
            out.update(kind="file", steps=[], dirty=False)
            return out
        steps = self.workspace.log()
        out.update(
            kind="workspace",
            steps=steps,
            head=steps[0] if steps else None,
            dirty=not self.workspace.is_clean(),
        )
        return out


def _handler(source: ScoreSource):
    page = resources.files("gpx_composer").joinpath("web/index.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            query = parse_qs(url.query)
            try:
                if url.path in ("/", "/index.html"):
                    self._send(200, page, "text/html; charset=utf-8")
                elif url.path == "/api/state":
                    self._send(200, json.dumps(source.state()).encode(), "application/json")
                elif url.path == "/score.gpx":
                    rev = query.get("rev", [None])[0]
                    self._send(200, source.gpx(rev), "application/octet-stream")
                else:
                    self._send(404, b"not found", "text/plain")
            except (WorkspaceError, FileNotFoundError, ValueError) as e:
                self._send(HTTPStatus.BAD_REQUEST, str(e).encode(), "text/plain; charset=utf-8")
            except (BrokenPipeError, ConnectionResetError):
                pass

    return Handler


def serve(target: str | Path | None = None, port: int = 8765, open_browser: bool = False, host: str = "127.0.0.1") -> None:
    if target is None:
        target = latest_workspace()
        if target is None:
            raise WorkspaceError("no workspace under work/; pass a workspace or .gpx file, or run `gpx extract` first")
    source = ScoreSource(target)
    try:
        httpd = ThreadingHTTPServer((host, port), _handler(source))
    except OSError as e:
        raise WorkspaceError(f"cannot listen on {host}:{port} ({e.strerror}); try --port") from e
    url = f"http://{host}:{port}/"
    print(f"serving {source.path} at {url}  (Ctrl+C to stop)", flush=True)
    source.gpx()  # warm the cache so the first page load is quick
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
