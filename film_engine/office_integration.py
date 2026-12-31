"""Framework-agnostic office integration layer + standalone stdlib HTTP server (port 8766).

Can be used in two ways:
1. Standalone server: 'python -m film_engine serve --port 8766' and linked from PyNexus Global
   office (port 8765) with a single button.
2. Imported directly into any Python web server (http.server, Flask, FastAPI) via FilmEngineController.
"""

from __future__ import annotations

import json
import mimetypes
import threading
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

from .config import load_config, safe_print
from .parser import slugify
from .pipeline import FilmProject

STATIC_DIR = Path(__file__).resolve().parent / "static"


class FilmEngineController:
    """Framework-agnostic controller for managing film projects and background jobs."""

    def __init__(
        self,
        projects_dir: str | Path = "projects",
        cfg: Optional[Dict[str, Any]] = None,
        default_mock: bool = False,
    ):
        self.projects_dir = Path(projects_dir)
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg or load_config()
        self.default_mock = default_mock
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _project_path(self, slug: str) -> Path:
        safe_slug = slugify(slug)
        return self.projects_dir / safe_slug

    def list_projects(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for p in sorted(self.projects_dir.iterdir()):
            if not p.is_dir() or not (p / "project.json").exists():
                continue
            proj = FilmProject(p, cfg=self.cfg)
            sc = proj.state.get("script") or {}
            out.append({
                "slug": p.name,
                "title": sc.get("title", p.name),
                "stage": proj.state.get("stage", "init"),
                "cast_approved": proj.state.get("cast_approved", False),
                "cost": proj.state.get("cost", {}),
                "has_final": (p / "final.mp4").exists(),
                "updated_at": proj.state.get("updated_at", ""),
            })
        return out

    def get_project(self, slug: str) -> Dict[str, Any]:
        p = self._project_path(slug)
        if not (p / "project.json").exists():
            raise FileNotFoundError(f"Project '{slug}' not found")
        proj = FilmProject(p, cfg=self.cfg)
        data = dict(proj.state)
        data["slug"] = p.name
        data["job"] = self._jobs.get(p.name, {"running": False})
        data["has_final"] = (p / "final.mp4").exists()
        data["has_cast_sheet"] = (p / "refs" / "cast_sheet.jpg").exists()
        data["has_places_sheet"] = (p / "refs" / "places_sheet.jpg").exists()
        return data

    def _start_bg(self, slug: str, task_name: str, fn) -> Dict[str, Any]:
        with self._lock:
            cur = self._jobs.get(slug)
            if cur and cur.get("running"):
                raise RuntimeError(f"Project '{slug}' already has a running job: {cur.get('task')}")
            self._jobs[slug] = {"running": True, "task": task_name, "error": ""}

        def _runner() -> None:
            try:
                fn()
                with self._lock:
                    self._jobs[slug] = {"running": False, "task": task_name, "error": ""}
            except Exception as exc:
                safe_print(f"[server] Job {task_name} failed for {slug}: {exc}")
                traceback.print_exc()
                p = self._project_path(slug)
                if (p / "project.json").exists():
                    pr = FilmProject(p, cfg=self.cfg)
                    pr.state["last_error"] = str(exc)
                    pr.save()
                with self._lock:
                    self._jobs[slug] = {"running": False, "task": task_name, "error": str(exc)}

        t = threading.Thread(target=_runner, daemon=True)
        t.start()
        return {"slug": slug, "started": task_name}

    def create_project(
        self,
        mode: str,
        content: str = "",
        slug: str = "",
        series: str = "The Untold Lives",
        part_number: int = 1,
        mock: Optional[bool] = None,
        genre: str = "",
        parts: int = 1,
        setting: str = "",
    ) -> Dict[str, Any]:
        use_mock = self.default_mock if mock is None else bool(mock)
        base_slug = slugify(slug or genre or content[:32] or "film")
        p = self._project_path(base_slug)
        proj = FilmProject(p, cfg=self.cfg)

        def _task() -> None:
            client = proj.make_client(mock=True if use_mock else None)
            if mode == "brain":
                proj.write_from_brain(
                    genre=genre or None,
                    setting=setting or None,
                    parts=int(parts or 1),
                    idea_hint=content,
                    series=series or None,
                )
            elif mode == "idea":
                proj.write_from_idea(content, client, series=series, part_number=part_number)
            else:
                proj.ingest_script_markdown(content)
            proj.step_cast(client, overwrite=False)

        self._start_bg(p.name, "create_and_cast", _task)
        return {"slug": p.name, "status": "creating_cast"}

    def regenerate_ref(self, slug: str, name: str, note: str = "", mock: Optional[bool] = None) -> Dict[str, Any]:
        use_mock = self.default_mock if mock is None else bool(mock)
        p = self._project_path(slug)
        proj = FilmProject(p, cfg=self.cfg)

        def _task() -> None:
            client = proj.make_client(mock=use_mock)
            proj.step_regen_ref(client, name, note=note)

        return self._start_bg(p.name, f"regen_ref:{name}", _task)

    def rate_project(self, slug: str, rating: int) -> Dict[str, Any]:
        p = self._project_path(slug)
        if not (p / "project.json").exists():
            raise FileNotFoundError(f"Project '{slug}' not found")
        proj = FilmProject(p, cfg=self.cfg)
        r = proj.rate_project(rating)
        return {"slug": p.name, "rating": r}

    def approve_and_produce(self, slug: str, mock: Optional[bool] = None) -> Dict[str, Any]:
        use_mock = self.default_mock if mock is None else bool(mock)
        p = self._project_path(slug)
        proj = FilmProject(p, cfg=self.cfg)
        proj.step_approve_cast()

        def _task() -> None:
            client = proj.make_client(mock=True if use_mock else None)
            proj.step_shoot(client)
            qc = proj.step_qc(client=client, allow_retakes=True)
            proj.step_cut(qc_summary=qc)

        return self._start_bg(p.name, "shoot_qc_cut", _task)


def make_http_handler(controller: FilmEngineController):
    """Build a stdlib BaseHTTPRequestHandler bound to controller."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            safe_print(f"[http] {self.address_string()} - {fmt % args}")

        def _send_json(self, obj: Any, status: int = 200) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, path: Path) -> None:
            if not path.exists() or not path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "File not found")
                return
            mime, _ = mimetypes.guess_type(str(path))
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            try:
                if path in ("/", "/index.html"):
                    self._send_file(STATIC_DIR / "index.html")
                elif path == "/api/projects":
                    self._send_json({"projects": controller.list_projects()})
                elif path.startswith("/api/projects/"):
                    slug = path.split("/")[3]
                    self._send_json(controller.get_project(slug))
                elif path.startswith("/files/"):
                    rel = Path(path[len("/files/"):])
                    target = (controller.projects_dir / rel).resolve()
                    if not str(target).startswith(str(controller.projects_dir.resolve())):
                        self.send_error(HTTPStatus.FORBIDDEN, "Forbidden")
                        return
                    self._send_file(target)
                else:
                    self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            except FileNotFoundError as exc:
                self._send_json({"error": str(exc)}, status=404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            try:
                body = self._read_json()
                if path == "/api/projects":
                    res = controller.create_project(
                        mode=body.get("mode", "script"),
                        content=body.get("content", ""),
                        slug=body.get("slug", ""),
                        series=body.get("series", "The Untold Lives"),
                        part_number=int(body.get("part_number", 1)),
                        mock=body.get("mock"),
                        genre=body.get("genre", ""),
                        parts=int(body.get("parts", 1) or 1),
                        setting=body.get("setting", ""),
                    )
                    self._send_json(res, status=202)
                elif path.startswith("/api/projects/") and path.endswith("/approve"):
                    slug = path.split("/")[3]
                    res = controller.approve_and_produce(slug, mock=body.get("mock"))
                    self._send_json(res, status=202)
                elif path.startswith("/api/projects/") and path.endswith("/rate"):
                    slug = path.split("/")[3]
                    res = controller.rate_project(slug, rating=int(body.get("rating", 5)))
                    self._send_json(res, status=200)
                elif path.startswith("/api/projects/") and path.endswith("/regen"):
                    slug = path.split("/")[3]
                    res = controller.regenerate_ref(
                        slug,
                        name=body.get("name", ""),
                        note=body.get("note", ""),
                        mock=body.get("mock"),
                    )
                    self._send_json(res, status=202)
                else:
                    self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=400)

    return Handler


def run_server(
    host: str = "127.0.0.1",
    port: int = 8766,
    projects_dir: str | Path = "projects",
    cfg: Optional[Dict[str, Any]] = None,
    default_mock: bool = False,
) -> None:
    controller = FilmEngineController(projects_dir=projects_dir, cfg=cfg, default_mock=default_mock)
    server = ThreadingHTTPServer((host, port), make_http_handler(controller))
    safe_print(f"Grok Film Engine UI running at http://{host}:{port} (mock={default_mock})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        safe_print("\nShutting down Grok Film Engine server.")
        server.server_close()
