"""Lightweight stdlib HTTP + SSE server for the ai-cad 3D preview page.

Serves:
  - Static Vite build from `frontend/dist/` (when built)
  - `/api/health`
  - `/api/sessions`
  - `/api/models/<session_id>/<version_id>`
  - `/api/models/<session_id>/<version_id>/glb`
  - `/api/models/<session_id>/<version_id>/topology`
  - `/api/models/<session_id>/<version_id>/download/<kind>`
  - `POST /api/models/<session_id>/<version_id>/recalculate`
  - `POST /api/notify` (push active `session_id`/`version_id` to SSE clients)
  - `/api/events` (SSE live reload stream)
"""

from __future__ import annotations

import json
import mimetypes
import os
import queue
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from app.config import Settings
from app.mcp_server import CADToolService

_DEFAULT_DIST_DIR = Path(__file__).resolve().parents[3] / "frontend" / "dist"

# Explicit static asset MIME table so Windows registry overrides (e.g. `.js -> text/plain`)
# never break ES module loading (`<script type="module">`) in Chromium/Edge/Firefox.
_STATIC_MIME_TYPES: dict[str, str] = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".wasm": "application/wasm",
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".map": "application/json; charset=utf-8",
}


class _SSEBroker:
    """Thread-safe fan-out queue for Server-Sent Events."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: list[queue.Queue[str]] = []

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=32)
        with self._lock:
            self._clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            if q in self._clients:
                self._clients.remove(q)

    def publish(self, event: str, payload: dict[str, Any]) -> int:
        msg = f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        delivered = 0
        with self._lock:
            for q in list(self._clients):
                try:
                    q.put_nowait(msg)
                    delivered += 1
                except queue.Full:
                    pass
        return delivered


class ViewerServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding CADToolService, static dist dir, and SSE broker."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        service: CADToolService,
        dist_dir: Path | None = None,
        initial_session_id: str | None = None,
        initial_version_id: str | None = None,
    ) -> None:
        self.service = service
        self.dist_dir = (dist_dir or _DEFAULT_DIST_DIR).resolve()
        self.initial_session_id = initial_session_id
        self.initial_version_id = initial_version_id
        self.broker = _SSEBroker()
        super().__init__(server_address, _ViewerRequestHandler)

    @property
    def base_url(self) -> str:
        host, port = self.server_address[:2]
        display_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
        return f"http://{display_host}:{port}"


class _ViewerRequestHandler(BaseHTTPRequestHandler):
    server: ViewerServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep stdout clean for CLI JSON output; errors still go through HTTP responses.
        return

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(
        self,
        file_path: Path,
        *,
        content_type: str | None = None,
        as_attachment: bool = False,
    ) -> None:
        if not file_path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"File not found: {file_path.name}"})
            return
        data = file_path.read_bytes()
        ctype = (
            content_type
            or _STATIC_MIME_TYPES.get(file_path.suffix.lower())
            or mimetypes.guess_type(str(file_path))[0]
            or "application/octet-stream"
        )
        self.send_response(HTTPStatus.OK)
        self._send_cors_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if as_attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{file_path.name}"')
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        parts = [p for p in path.split("/") if p]

        try:
            if path == "/api/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "ai-cad-viewer",
                        "pid": os.getpid(),
                        "port": self.server.server_address[1],
                        "data_dir": str(self.server.service.artifacts.data_dir),
                        "initial_session_id": self.server.initial_session_id,
                        "initial_version_id": self.server.initial_version_id,
                    },
                )
                return

            if path == "/api/events":
                self._handle_sse()
                return

            if path == "/api/sessions":
                qs = urllib.parse.parse_qs(parsed.query)
                limit = int(qs.get("limit", ["30"])[0])
                data = self.server.service.list_models(limit=limit)
                data["initial_session_id"] = self.server.initial_session_id
                data["initial_version_id"] = self.server.initial_version_id
                self._send_json(HTTPStatus.OK, data)
                return

            if len(parts) >= 4 and parts[0] == "api" and parts[1] == "models":
                session_id = urllib.parse.unquote(parts[2])
                version_id = urllib.parse.unquote(parts[3])

                if len(parts) == 4:
                    model = self.server.service.get_model(
                        session_id=session_id,
                        version_id=version_id,
                        include_script=False,
                    )
                    session_info = self.server.service.list_models(session_id=session_id)
                    model["session_versions"] = session_info.get("versions", [])
                    self._send_json(HTTPStatus.OK, model)
                    return

                sub = parts[4]
                if sub == "glb" and len(parts) == 5:
                    glb = self.server.service.artifacts.get_artifact_path(
                        session_id, version_id, "glb"
                    )
                    if glb is None:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "GLB artifact not found."})
                        return
                    self._send_file(glb, content_type="model/gltf-binary")
                    return

                if sub == "topology" and len(parts) == 5:
                    topo = self.server.service.artifacts.get_artifact_path(
                        session_id, version_id, "topology_map"
                    )
                    if topo is None:
                        self._send_json(
                            HTTPStatus.NOT_FOUND, {"error": "topology_map.json not found."}
                        )
                        return
                    self._send_file(topo, content_type="application/json; charset=utf-8")
                    return

                if sub == "download" and len(parts) == 6:
                    kind = parts[5]
                    if kind not in ("step", "glb", "stl", "script", "topology_map"):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid kind: {kind}"})
                        return
                    art = self.server.service.artifacts.get_artifact_path(
                        session_id, version_id, kind
                    )
                    if art is None:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"{kind} not found."})
                        return
                    self._send_file(art, as_attachment=True)
                    return

            if path.startswith("/api/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown API endpoint: {path}"})
                return

            self._serve_static(path)
        except KeyError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"{type(exc).__name__}: {exc}"},
            )

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        try:
            if parsed.path == "/api/notify":
                content_len = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(content_len) if content_len > 0 else b"{}"
                body = json.loads(raw.decode("utf-8"))
                session_id = body.get("session_id")
                version_id = body.get("version_id")
                if not isinstance(session_id, str) or not session_id:
                    raise ValueError("session_id is required")
                if version_id is not None and not isinstance(version_id, str):
                    raise ValueError("version_id must be a string when provided")
                self.server.initial_session_id = session_id
                self.server.initial_version_id = version_id
                clients_notified = 0
                if version_id:
                    clients_notified = self.server.broker.publish(
                        "model_updated",
                        {
                            "session_id": session_id,
                            "version_id": version_id,
                        },
                    )
                url = self.server.base_url
                if session_id and version_id:
                    qs = urllib.parse.urlencode({"session": session_id, "version": version_id})
                    url = f"{url}/?{qs}"
                elif session_id:
                    qs = urllib.parse.urlencode({"session": session_id})
                    url = f"{url}/?{qs}"
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "session_id": session_id,
                        "version_id": version_id,
                        "url": url,
                        "clients_notified": clients_notified,
                    },
                )
                return

            if (
                len(parts) == 5
                and parts[0] == "api"
                and parts[1] == "models"
                and parts[4] == "recalculate"
            ):
                session_id = urllib.parse.unquote(parts[2])
                version_id = urllib.parse.unquote(parts[3])
                content_len = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(content_len) if content_len > 0 else b"{}"
                body = json.loads(raw.decode("utf-8"))
                params_override = body.get("params_override") or {}
                disabled_steps = body.get("disabled_steps")
                result = self.server.service.recalculate_params(
                    session_id=session_id,
                    version_id=version_id,
                    params_override=params_override,
                    disabled_steps=disabled_steps,
                )
                if result.get("status") == "ok":
                    self.server.broker.publish(
                        "model_updated",
                        {
                            "session_id": session_id,
                            "version_id": result["version_id"],
                            "parent_version_id": version_id,
                        },
                    )
                status = (
                    HTTPStatus.OK
                    if result.get("status") == "ok"
                    else HTTPStatus.UNPROCESSABLE_ENTITY
                )
                self._send_json(status, result)
                return

            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": f"Unknown POST endpoint: {parsed.path}"},
            )
        except KeyError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"{type(exc).__name__}: {exc}"},
            )

    def _handle_sse(self) -> None:
        self.send_response(HTTPStatus.OK)
        self._send_cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        q = self.server.broker.subscribe()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15.0)
                    self.wfile.write(msg.encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.broker.unsubscribe(q)

    def _serve_static(self, req_path: str) -> None:
        dist = self.server.dist_dir
        if not dist.is_dir():
            html = (
                b"<!doctype html><html><body style='font-family:sans-serif;background:#09090b;"
                b"color:#e4e4e7;padding:32px'><h2>ai-cad 3D Viewer Server</h2>"
                b"<p>Frontend bundle not built yet. Run <code>npm run build</code> in "
                b"<code>frontend/</code>.</p></body></html>"
            )
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        rel = req_path.lstrip("/") or "index.html"
        candidate = (dist / rel).resolve()
        try:
            candidate.relative_to(dist)
        except ValueError:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path"})
            return

        if candidate.is_file():
            self._send_file(candidate)
            return

        index_html = dist / "index.html"
        if index_html.is_file():
            self._send_file(index_html, content_type="text/html; charset=utf-8")
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "index.html not found"})


def create_viewer_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    settings: Settings | None = None,
    service: CADToolService | None = None,
    dist_dir: Path | None = None,
    initial_session_id: str | None = None,
    initial_version_id: str | None = None,
) -> ViewerServer:
    """Create and bind a local ViewerServer instance."""
    svc = service or CADToolService(settings or Settings())
    return ViewerServer(
        (host, port),
        service=svc,
        dist_dir=dist_dir,
        initial_session_id=initial_session_id,
        initial_version_id=initial_version_id,
    )
